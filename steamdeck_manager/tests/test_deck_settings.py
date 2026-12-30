"""Unit-тесты системных настроек Deck (core.deck_settings + диалог)."""

from __future__ import annotations

import os
import unittest
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from steamdeck_manager.core import CommandResult, DeckSSHError
from steamdeck_manager.core.deck_settings import (
    DEFAULT_USER,
    DeckSettings,
    DeckSettingsError,
    apply_hostname,
    apply_locale,
    apply_timezone,
    build_chpasswd_command,
    build_chpasswd_stdin,
    build_enable_ssh_command,
    build_read_command,
    build_set_hostname_command,
    build_set_locale_command,
    build_set_timezone_command,
    build_sudo_stdin,
    change_password,
    enable_ssh,
    parse_hostname,
    parse_locale,
    parse_settings_output,
    parse_ssh_active,
    parse_ssh_enabled,
    parse_timezone,
    read_settings,
    validate_hostname,
    validate_locale,
    validate_password,
    validate_timezone,
    validate_username,
)
from steamdeck_manager.tests.fakes import RecordingSSH


class DeckSettingsCoreTests(unittest.TestCase):
    def test_validators(self) -> None:
        self.assertEqual(validate_hostname("steamdeck"), "steamdeck")
        self.assertEqual(validate_hostname("  Deck-01  "), "Deck-01")
        self.assertEqual(validate_hostname("a"), "a")
        self.assertEqual(validate_hostname("a" * 63), "a" * 63)
        for bad in ("", "   ", "a" * 64, "bad host", "host;rm -rf /", "-bad", "bad-", "host\nname", "имя", "host_name", None):
            with self.assertRaises(DeckSettingsError, msg=repr(bad)):
                validate_hostname(bad)

        for good in ("Europe/Moscow", "UTC", "Etc/GMT+3", "America/Argentina/Buenos_Aires", " Europe/Moscow "):
            self.assertEqual(validate_timezone(good), good.strip())
        for bad in ("", "Europe/../etc", "/etc/passwd", "Europe/Moscow; ls", "Europe Moscow", "Europe//Moscow", "Europe/Moscow\n", "Europe/Moscow'", None):
            with self.assertRaises(DeckSettingsError, msg=repr(bad)):
                validate_timezone(bad)

        for good in ("ru_RU.UTF-8", "en_US.UTF-8", "C", "POSIX", "C.UTF-8", "de_DE.UTF-8@euro", "sr_RS@latin", "ru_RU"):
            self.assertEqual(validate_locale(good), good)
        for bad in ("", "ru_RU.UTF-8; id", "russian", "ru- RU", "RU_ru.UTF-8", "ru_RU.UTF-8\n", "ru_RU.UTF-8'", None):
            with self.assertRaises(DeckSettingsError, msg=repr(bad)):
                validate_locale(bad)

        self.assertEqual(validate_password("secret"), "secret")
        self.assertEqual(validate_password(" pa ss "), " pa ss ")
        for bad in ("", "   ", "a\nb", "a\rb", "a\x00b", None, 123):
            with self.assertRaises(DeckSettingsError, msg=repr(bad)) as ctx:
                validate_password(bad, label="Новый пароль")
            self.assertNotIn("a\nb", str(ctx.exception))
        self.assertEqual(validate_username("deck"), "deck")
        self.assertEqual(validate_username("deck_test-1"), "deck_test-1")
        for bad in ("", "Deck", "1deck", "root;id", "deck\n", None):
            with self.assertRaises(DeckSettingsError, msg=repr(bad)):
                validate_username(bad)

    def test_builders(self) -> None:
        cmd = build_read_command()
        for needle in (
            "hostnamectl --static",
            "hostname",
            "timedatectl show -p Timezone --value",
            "localectl status",
            "systemctl is-enabled sshd",
            "systemctl is-active sshd",
            "@@HOSTNAME@@",
            "@@TIMEZONE@@",
            "@@LOCALE@@",
            "@@SSH_ENABLED@@",
            "@@SSH_ACTIVE@@",
        ):
            self.assertIn(needle, cmd)

        self.assertEqual(
            build_set_hostname_command("deck-home"),
            "sudo -S -p '' hostnamectl set-hostname deck-home",
        )
        self.assertEqual(
            build_set_timezone_command("Europe/Moscow"),
            "sudo -S -p '' timedatectl set-timezone Europe/Moscow",
        )
        self.assertEqual(
            build_set_locale_command("ru_RU.UTF-8"),
            "sudo -S -p '' localectl set-locale LANG=ru_RU.UTF-8",
        )
        self.assertEqual(build_enable_ssh_command(), "sudo -S -p '' systemctl enable --now sshd")
        self.assertEqual(build_chpasswd_command(), "sudo -S -p '' chpasswd")
        self.assertEqual(build_chpasswd_command("deck"), "sudo -S -p '' chpasswd")
        self.assertEqual(build_sudo_stdin("pw"), "pw\n")
        self.assertEqual(build_chpasswd_stdin("pw", "newpass"), "pw\ndeck:newpass\n")
        self.assertEqual(build_chpasswd_stdin("pw", "newpass", "deck2"), "pw\ndeck2:newpass\n")
        self.assertEqual(DEFAULT_USER, "deck")

        for key in ("hostname", "timezone", "locale"):
            builder = {
                "hostname": build_set_hostname_command,
                "timezone": build_set_timezone_command,
                "locale": build_set_locale_command,
            }[key]
            with self.assertRaises(DeckSettingsError):
                builder("bad value; rm -rf /")
        with self.assertRaises(DeckSettingsError):
            build_sudo_stdin("")
        with self.assertRaises(DeckSettingsError):
            build_sudo_stdin("bad\npwd")
        with self.assertRaises(DeckSettingsError):
            build_chpasswd_stdin("pw", "")
        with self.assertRaises(DeckSettingsError):
            build_chpasswd_stdin("pw", "line1\nline2")
        with self.assertRaises(DeckSettingsError):
            build_chpasswd_command("Root;id")

    def test_parse(self) -> None:
        out = "\r\n".join(
            [
                "@@HOSTNAME@@steamdeck",
                "@@TIMEZONE@@Europe/Moscow",
                "@@LOCALE@@ru_RU.UTF-8",
                "@@SSH_ENABLED@@enabled",
                "@@SSH_ACTIVE@@active",
                "garbage",
            ]
        )
        parsed = parse_settings_output(out)
        self.assertIsInstance(parsed, DeckSettings)
        self.assertEqual(parsed.hostname, "steamdeck")
        self.assertEqual(parsed.timezone, "Europe/Moscow")
        self.assertEqual(parsed.locale, "ru_RU.UTF-8")
        self.assertTrue(parsed.ssh_enabled)
        self.assertTrue(parsed.ssh_active)

        disabled = parse_settings_output(
            "@@HOSTNAME@@deck\n@@TIMEZONE@@UTC\n@@LOCALE@@C.UTF-8\n"
            "@@SSH_ENABLED@@disabled\n@@SSH_ACTIVE@@inactive\n"
        )
        self.assertFalse(disabled.ssh_enabled)
        self.assertFalse(disabled.ssh_active)
        self.assertEqual(disabled.hostname, "deck")
        self.assertEqual(disabled.timezone, "UTC")
        self.assertEqual(disabled.locale, "C.UTF-8")

        empty = parse_settings_output("")
        self.assertEqual(empty, DeckSettings())
        self.assertEqual(parse_settings_output(None), DeckSettings())  # type: ignore[arg-type]

        # состояния служб
        self.assertTrue(parse_ssh_enabled("enabled"))
        self.assertTrue(parse_ssh_enabled("@@SSH_ENABLED@@enabled-runtime\n"))
        self.assertFalse(parse_ssh_enabled("disabled"))
        self.assertFalse(parse_ssh_enabled("@@SSH_ENABLED@@static\n"))
        self.assertFalse(parse_ssh_enabled("@@SSH_ENABLED@@\n"))
        self.assertTrue(parse_ssh_active("active\n"))
        self.assertTrue(parse_ssh_active("@@SSH_ACTIVE@@reloading\n"))
        self.assertFalse(parse_ssh_active("failed\n"))
        self.assertFalse(parse_ssh_active("inactive\n"))
        self.assertFalse(parse_ssh_active(""))

        # простые fallback-значения
        self.assertEqual(parse_hostname("steamdeck\n"), "steamdeck")
        self.assertEqual(parse_hostname("@@"), "")
        self.assertEqual(parse_hostname("@@HOSTNAME@@\n"), "")
        self.assertEqual(parse_hostname("bad host name"), "")
        self.assertEqual(parse_timezone("Time zone: Europe/Moscow (MSK, +0300)\n"), "Europe/Moscow")
        self.assertEqual(parse_timezone("UTC"), "UTC")
        self.assertEqual(parse_timezone("garbage stuff"), "")
        self.assertEqual(parse_timezone("@@TIMEZONE@@\n"), "")
        self.assertEqual(parse_locale("System Locale: LANG=ru_RU.UTF-8\n"), "ru_RU.UTF-8")
        self.assertEqual(parse_locale("LANG=C.UTF-8"), "C.UTF-8")
        self.assertEqual(parse_locale("ru_RU.UTF-8"), "ru_RU.UTF-8")
        self.assertEqual(parse_locale("@@LOCALE@@garbage value\n"), "")
        self.assertEqual(parse_locale(None), "")  # type: ignore[arg-type]
        self.assertEqual(parse_hostname(None), "")  # type: ignore[arg-type]
        self.assertEqual(parse_timezone(None), "")  # type: ignore[arg-type]

    def test_read_settings(self) -> None:
        stdout = (
            "@@HOSTNAME@@steamdeck\n"
            "@@TIMEZONE@@Europe/Moscow\n"
            "@@LOCALE@@ru_RU.UTF-8\n"
            "@@SSH_ENABLED@@enabled\n"
            "@@SSH_ACTIVE@@active\n"
        )
        ssh = RecordingSSH([CommandResult("cmd", stdout, "", 0)])
        settings = read_settings(ssh)
        self.assertEqual(len(ssh.commands), 1)
        self.assertEqual(ssh.commands[0][0], build_read_command())
        self.assertEqual(ssh.commands[0][1], 20.0)
        self.assertIsNone(ssh.commands[0][2])
        self.assertEqual(settings.hostname, "steamdeck")
        self.assertTrue(settings.ssh_enabled and settings.ssh_active)

        ssh_err = RecordingSSH([DeckSSHError("timeout")])
        with self.assertRaises(DeckSSHError):
            read_settings(ssh_err)

    def test_apply_functions(self) -> None:
        ssh = RecordingSSH([CommandResult("cmd", "ok", "", 0)])
        res = apply_hostname(ssh, " deck-home ", sudo_password="pw")
        self.assertEqual(res.exit_code, 0)
        self.assertEqual(ssh.commands[0][0], "sudo -S -p '' hostnamectl set-hostname deck-home")
        self.assertEqual(ssh.commands[0][1], 30.0)
        self.assertEqual(ssh.commands[0][2], "pw\n")

        ssh_tz = RecordingSSH()
        apply_timezone(ssh_tz, "UTC", sudo_password="pw")
        self.assertEqual(ssh_tz.commands[0][0], "sudo -S -p '' timedatectl set-timezone UTC")
        self.assertEqual(ssh_tz.commands[0][2], "pw\n")

        ssh_loc = RecordingSSH()
        apply_locale(ssh_loc, "en_US.UTF-8", sudo_password="pw")
        self.assertEqual(
            ssh_loc.commands[0][0], "sudo -S -p '' localectl set-locale LANG=en_US.UTF-8"
        )
        self.assertEqual(ssh_loc.commands[0][2], "pw\n")

        ssh_ssh = RecordingSSH()
        enable_ssh(ssh_ssh, sudo_password="pw")
        self.assertEqual(ssh_ssh.commands[0][0], "sudo -S -p '' systemctl enable --now sshd")
        self.assertEqual(ssh_ssh.commands[0][2], "pw\n")

        # валидация и отсутствие sudo-пароля — до выполнения SSH-команд
        ssh_bad = RecordingSSH()
        with self.assertRaises(DeckSettingsError):
            apply_hostname(ssh_bad, "bad host", sudo_password="pw")
        with self.assertRaises(DeckSettingsError):
            apply_timezone(ssh_bad, "UTC", sudo_password=None)
        with self.assertRaises(DeckSettingsError):
            apply_locale(ssh_bad, "ru_RU.UTF-8", sudo_password="")
        with self.assertRaises(DeckSettingsError):
            enable_ssh(ssh_bad, sudo_password="pw\nline")
        with self.assertRaises(DeckSettingsError):
            change_password(ssh_bad, "", sudo_password="pw")
        with self.assertRaises(DeckSettingsError):
            change_password(ssh_bad, "new\npass", sudo_password="pw")
        with self.assertRaises(DeckSettingsError):
            change_password(ssh_bad, "newpass", sudo_password=None)
        with self.assertRaises(DeckSettingsError):
            change_password(ssh_bad, "newpass", sudo_password="bad\npw")
        self.assertEqual(ssh_bad.commands, [])

        ssh_err = RecordingSSH([DeckSSHError("down")])
        with self.assertRaises(DeckSSHError):
            apply_timezone(ssh_err, "UTC", sudo_password="pw")

    def test_change_password(self) -> None:
        ssh = RecordingSSH([CommandResult("cmd", "", "ok", 0)])
        res = change_password(ssh, "NewSecret123", sudo_password="pw")
        self.assertEqual(res.exit_code, 0)
        command, timeout, stdin_text = ssh.commands[0]
        self.assertEqual(command, "sudo -S -p '' chpasswd")
        self.assertEqual(timeout, 30.0)
        self.assertEqual(stdin_text, "pw\ndeck:NewSecret123\n")
        self.assertNotIn("NewSecret123", command)
        self.assertNotIn("NewSecret123", res.command)
        # пользовательское имя пользователя
        ssh2 = RecordingSSH()
        change_password(ssh2, "NewSecret123", sudo_password="pw", user="deck2")
        self.assertEqual(ssh2.commands[0][2], "pw\ndeck2:NewSecret123\n")
        # ошибка пароля не раскрывает сам пароль
        with self.assertRaises(DeckSettingsError) as ctx:
            change_password(RecordingSSH(), "SecretValue\n", sudo_password="pw")
        self.assertNotIn("SecretValue", str(ctx.exception))


class DeckSettingsDialogTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        try:
            from PySide6.QtWidgets import QApplication
        except Exception as exc:  # pragma: no cover
            raise unittest.SkipTest(f"PySide6 недоступен: {exc}")
        cls.app = QApplication.instance() or QApplication(["deckdeck-deck-settings-test"])

    def _host(self):
        import types

        calls = []

        def run_remote(name, fn, on_ok=None, on_err=None, auto_reconnect=True, use_lock=True):
            calls.append({"name": name, "fn": fn, "on_ok": on_ok, "on_err": on_err})

        host = types.SimpleNamespace(
            connected=True,
            status={},
            run_remote=run_remote,
            confirm=mock.Mock(return_value=True),
            current_sudo_password=mock.Mock(return_value="pw"),
            set_status=mock.Mock(),
            notify=mock.Mock(),
            msg_info=mock.Mock(),
            msg_error=mock.Mock(),
            require_connection=mock.Mock(return_value=True),
            _calls=calls,
        )
        return host

    _MARKERS = (
        "@@HOSTNAME@@steamdeck\n"
        "@@TIMEZONE@@Europe/Moscow\n"
        "@@LOCALE@@ru_RU.UTF-8\n"
        "@@SSH_ENABLED@@enabled\n"
        "@@SSH_ACTIVE@@active\n"
    )

    def _loaded_dialog(self, host, markers: str = _MARKERS):
        from steamdeck_manager.gui.deck_settings_dialog import DeckSettingsDialog

        dlg = DeckSettingsDialog(None, host)
        self.addCleanup(dlg.deleteLater)
        read_call = host._calls[0]
        self.assertEqual(read_call["name"], "deck-settings-read")
        ssh = RecordingSSH([CommandResult("cmd", markers, "", 0)])
        settings = read_call["fn"](ssh, None)
        read_call["on_ok"](settings)
        self.assertIsNone(dlg._busy)
        return dlg

    def test_dialog_reads_and_prefills(self) -> None:
        from steamdeck_manager.gui.deck_settings_dialog import DeckSettingsDialog

        host = self._host()
        dlg = DeckSettingsDialog(None, host)
        self.addCleanup(dlg.deleteLater)
        self.assertEqual(len(host._calls), 1)
        self.assertEqual(host._calls[0]["name"], "deck-settings-read")
        self.assertEqual(dlg._busy, "read")
        self.assertFalse(dlg._fields["hostname"]["edit"].isEnabled())
        self.assertFalse(dlg._fields["hostname"]["btn"].isEnabled())
        self.assertFalse(dlg.btn_refresh.isEnabled())
        self.assertIn("Проверяется", dlg.ssh_chip._text)

        read_call = host._calls[0]
        ssh = RecordingSSH([CommandResult("cmd", self._MARKERS, "", 0)])
        settings = read_call["fn"](ssh, None)
        self.assertEqual(ssh.commands[0][0], build_read_command())
        read_call["on_ok"](settings)
        self.assertIsNone(dlg._busy)
        self.assertEqual(dlg._fields["hostname"]["edit"].text(), "steamdeck")
        self.assertEqual(dlg._fields["timezone"]["edit"].text(), "Europe/Moscow")
        self.assertEqual(dlg._fields["locale"]["edit"].text(), "ru_RU.UTF-8")
        self.assertTrue(dlg._fields["hostname"]["edit"].isEnabled())
        self.assertTrue(dlg._fields["hostname"]["btn"].isEnabled())
        self.assertTrue(dlg.btn_refresh.isEnabled())
        self.assertIn("SSH включён", dlg.ssh_chip._text)
        self.assertFalse(dlg.btn_enable_ssh.isEnabled())
        self.assertIn("уже включён", dlg.btn_enable_ssh.text())
        self.assertNotIn("pw", dlg.status_label.text())

        # выключенный SSH: кнопка включения активна
        dlg._on_read(
            dlg._seq,
            DeckSettings(hostname="deck", timezone="UTC", locale="C.UTF-8", ssh_enabled=False, ssh_active=False),
        )
        self.assertIn("SSH выключен", dlg.ssh_chip._text)
        self.assertTrue(dlg.btn_enable_ssh.isEnabled())
        self.assertEqual(dlg.btn_enable_ssh.text(), "Включить SSH")
        # включён, но не запущен
        dlg._on_read(
            dlg._seq,
            DeckSettings(hostname="deck", timezone="UTC", locale="C.UTF-8", ssh_enabled=True, ssh_active=False),
        )
        self.assertIn("не запущен", dlg.ssh_chip._text)
        self.assertTrue(dlg.btn_enable_ssh.isEnabled())
        self.assertEqual(dlg.btn_enable_ssh.text(), "Запустить SSH")

    def test_apply_hostname_flow(self) -> None:
        host = self._host()
        dlg = self._loaded_dialog(host)
        host._calls.clear()
        host.confirm.reset_mock()

        dlg._fields["hostname"]["edit"].setText("deck-home")
        dlg._apply_field("hostname")
        host.confirm.assert_called_once()
        apply_calls = [c for c in host._calls if c["name"] == "deck-settings-apply"]
        self.assertEqual(len(apply_calls), 1)
        self.assertEqual(dlg._busy, "hostname")
        self.assertFalse(dlg._fields["hostname"]["btn"].isEnabled())
        self.assertTrue(dlg.progress.isVisibleTo(dlg))

        ssh = RecordingSSH([CommandResult("cmd", "", "", 0)])
        result = apply_calls[0]["fn"](ssh, None)
        self.assertEqual(ssh.commands[0][0], "sudo -S -p '' hostnamectl set-hostname deck-home")
        self.assertEqual(ssh.commands[0][2], "pw\n")
        self.assertEqual(result.exit_code, 0)
        apply_calls[0]["on_ok"](result)
        self.assertIsNone(dlg._busy)
        host.msg_info.assert_called_once()
        self.assertIn("Имя хоста изменено", dlg.status_label.text())
        self.assertEqual(dlg._settings.hostname, "deck-home")
        self.assertTrue(dlg._fields["hostname"]["btn"].isEnabled())
        self.assertFalse(dlg.progress.isVisibleTo(dlg))
        self.assertFalse([c for c in host._calls if c["name"] == "deck-settings-read"])

        # ошибка sudo: сообщение об ошибке, без автоперечитывания
        host._calls.clear()
        host.msg_error.reset_mock()
        host.msg_info.reset_mock()
        dlg._fields["timezone"]["edit"].setText("UTC")
        dlg._apply_field("timezone")
        apply_call = [c for c in host._calls if c["name"] == "deck-settings-apply"][0]
        apply_call["on_ok"](CommandResult("cmd", "", "sudo: incorrect password", 1))
        self.assertIsNone(dlg._busy)
        host.msg_error.assert_called_once()
        host.msg_info.assert_not_called()
        self.assertIn("sudo-пароль", dlg.status_label.text())
        self.assertFalse([c for c in host._calls if c["name"] == "deck-settings-read"])

        # невалидное имя хоста — до подтверждения и SSH
        host._calls.clear()
        host.confirm.reset_mock()
        dlg._fields["hostname"]["edit"].setText("bad host; rm -rf /")
        dlg._apply_field("hostname")
        host.confirm.assert_not_called()
        self.assertEqual(host._calls, [])
        self.assertIn("Некорректное имя хоста", dlg.status_label.text())

        # отмена подтверждения
        dlg._fields["hostname"]["edit"].setText("deck-home")
        host.confirm.return_value = False
        dlg._apply_field("hostname")
        self.assertEqual(host._calls, [])
        self.assertIsNone(dlg._busy)

    def test_enable_ssh_flow(self) -> None:
        host = self._host()
        markers = self._MARKERS.replace("@@SSH_ENABLED@@enabled", "@@SSH_ENABLED@@disabled").replace(
            "@@SSH_ACTIVE@@active", "@@SSH_ACTIVE@@inactive"
        )
        dlg = self._loaded_dialog(host, markers)
        host._calls.clear()
        host.confirm.reset_mock()
        dlg._on_enable_ssh()
        host.confirm.assert_called_once()
        apply_calls = [c for c in host._calls if c["name"] == "deck-settings-apply"]
        self.assertEqual(len(apply_calls), 1)
        self.assertEqual(dlg._busy, "ssh")
        self.assertIn("Выполняется", dlg.ssh_chip._text)
        ssh = RecordingSSH([CommandResult("cmd", "", "", 0)])
        result = apply_calls[0]["fn"](ssh, None)
        self.assertEqual(ssh.commands[0][0], "sudo -S -p '' systemctl enable --now sshd")
        self.assertEqual(ssh.commands[0][2], "pw\n")
        apply_calls[0]["on_ok"](result)
        host.msg_info.assert_called_once()
        self.assertIn("SSH включена", dlg.status_label.text())
        self.assertIn("SSH включён", dlg.ssh_chip._text)
        self.assertFalse(dlg.btn_enable_ssh.isEnabled())
        self.assertFalse([c for c in host._calls if c["name"] == "deck-settings-read"])

        # если SSH уже включён — действие не запускается
        host2 = self._host()
        dlg2 = self._loaded_dialog(host2)
        host2._calls.clear()
        host2.confirm.reset_mock()
        dlg2._on_enable_ssh()
        host2.confirm.assert_not_called()
        self.assertEqual(host2._calls, [])

    def test_password_change_flow(self) -> None:
        from steamdeck_manager.gui import deck_settings_dialog as dsd

        host = self._host()
        dlg = self._loaded_dialog(host)
        host._calls.clear()
        host.confirm.reset_mock()

        # пустой и несовпадающий пароль — до подтверждения
        dlg.pwd_new.setText("")
        dlg.pwd_repeat.setText("")
        dlg._on_change_password()
        self.assertIn("не может быть пустым", dlg.status_label.text())
        dlg.pwd_new.setText("NewPass1")
        dlg.pwd_repeat.setText("NewPass2")
        dlg._on_change_password()
        self.assertIn("не совпадают", dlg.status_label.text())
        host.confirm.assert_not_called()
        self.assertEqual(host._calls, [])

        # успешная смена
        dlg.pwd_repeat.setText("NewPass1")
        dlg._on_change_password()
        host.confirm.assert_called_once()
        self.assertTrue(host.confirm.call_args.kwargs.get("danger"))
        apply_calls = [c for c in host._calls if c["name"] == "deck-settings-apply"]
        self.assertEqual(len(apply_calls), 1)
        self.assertEqual(dlg._busy, "password")
        ssh = RecordingSSH([CommandResult("cmd", "", "", 0)])
        result = apply_calls[0]["fn"](ssh, None)
        self.assertEqual(ssh.commands[0][0], "sudo -S -p '' chpasswd")
        self.assertEqual(ssh.commands[0][2], "pw\ndeck:NewPass1\n")
        apply_calls[0]["on_ok"](result)
        self.assertIsNone(dlg._busy)
        self.assertEqual(dlg.pwd_new.text(), "")
        self.assertEqual(dlg.pwd_repeat.text(), "")
        host.msg_info.assert_called_once()
        msg_text = host.msg_info.call_args[0][1]
        self.assertNotIn("NewPass1", msg_text)
        self.assertNotIn("NewPass1", dlg.status_label.text())
        self.assertIn("Пароль пользователя deck изменён", dlg.status_label.text())
        self.assertFalse([c for c in host._calls if c["name"] == "deck-settings-read"])
        self.assertTrue(dlg.btn_change_password.isEnabled())

        # пустой sudo-пароль (нет текущего и отмена ввода) — установка не стартует
        host2 = self._host()
        host2.current_sudo_password = mock.Mock(return_value=None)
        dlg2 = self._loaded_dialog(host2)
        host2._calls.clear()
        dlg2.pwd_new.setText("NewPass1")
        dlg2.pwd_repeat.setText("NewPass1")
        with mock.patch.object(dsd, "ask_password", return_value=""):
            dlg2._on_change_password()
        self.assertEqual([c for c in host2._calls if c["name"] == "deck-settings-apply"], [])
        self.assertIsNone(dlg2._busy)

        # ошибка выполнения (SSH/исключение)
        host2.msg_error.reset_mock()
        host2.current_sudo_password = mock.Mock(return_value="pw")
        dlg2._on_change_password()
        err_call = [c for c in host2._calls if c["name"] == "deck-settings-apply"][0]
        err_call["on_err"]("ssh down")
        host2.msg_error.assert_called_once()
        self.assertIsNone(dlg2._busy)
        self.assertIn("Ошибка", dlg2.status_label.text())

    def test_disconnected_and_connection_loss(self) -> None:
        from steamdeck_manager.gui.deck_settings_dialog import DeckSettingsDialog

        host = self._host()
        host.connected = False
        dlg = DeckSettingsDialog(None, host)
        self.addCleanup(dlg.deleteLater)
        self.assertEqual(host._calls, [])
        self.assertIn("Нет подключения", dlg.status_label.text())
        self.assertIn("Не проверено", dlg.ssh_chip._text)
        self.assertFalse(dlg._fields["hostname"]["btn"].isEnabled())
        self.assertFalse(dlg.btn_enable_ssh.isEnabled())
        self.assertFalse(dlg.btn_change_password.isEnabled())

        host2 = self._host()
        dlg2 = self._loaded_dialog(host2)
        dlg2._busy = "hostname"
        host2.connected = False
        dlg2._on_conn_tick()
        self.assertIsNone(dlg2._busy)
        self.assertIn("потеряно", dlg2.status_label.text())
        self.assertFalse(dlg2.progress.isVisibleTo(dlg2))
        self.assertFalse(dlg2._fields["hostname"]["edit"].isEnabled())
        host2._calls.clear()
        host2.connected = True
        dlg2._on_conn_tick()
        self.assertEqual(host2._calls[-1]["name"], "deck-settings-read")

    def test_read_error_renders(self) -> None:
        host = self._host()
        from steamdeck_manager.gui.deck_settings_dialog import DeckSettingsDialog

        dlg = DeckSettingsDialog(None, host)
        self.addCleanup(dlg.deleteLater)
        dlg._on_read_err(dlg._seq, "ssh down")
        self.assertIsNone(dlg._busy)
        self.assertIn("Не удалось прочитать настройки", dlg.status_label.text())
        self.assertIn("Не проверено", dlg.ssh_chip._text)
        self.assertFalse(dlg._fields["timezone"]["btn"].isEnabled())
        self.assertTrue(dlg.btn_refresh.isEnabled())
        self.assertFalse(dlg.progress.isVisibleTo(dlg))


if __name__ == "__main__":
    unittest.main()
