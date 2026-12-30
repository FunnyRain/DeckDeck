"""Unit-тесты «Доктора Deck» (core.doctor + диалог)."""

from __future__ import annotations

import os
import unittest
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from steamdeck_manager.core import CommandResult, DeckSSHError
from steamdeck_manager.core import doctor as doc
from steamdeck_manager.core.doctor import (
    AUDIO_FIX_COMMAND,
    CHECKS,
    DECKY_FIX_COMMAND,
    DISK_CLEANUP_COMMAND,
    FIX_COMMANDS,
    FIX_TIMEOUTS,
    NETWORK_FIX_COMMAND,
    SSH_FIX_COMMAND,
    STEAM_FIX_COMMAND,
    DoctorCheck,
    DoctorCheckSpec,
    DoctorError,
    apply_fix,
    build_checks_command,
    build_fix_command,
    get_check_spec,
    list_checks,
    parse_checks_output,
    run_checks,
)
from steamdeck_manager.tests.fakes import RecordingSSH

EXPECTED_KEYS = [
    "ssh_service",
    "steam",
    "decky_loader",
    "audio_server",
    "network",
    "gamescope",
    "disk_space",
    "sudo_access",
]

HEALTHY_OUTPUT = "\n".join(
    [
        "@@SSH_ACTIVE@@active",
        "@@STEAM@@running",
        "@@DECKY_BIN@@1",
        "@@DECKY_ACTIVE@@active",
        "@@AUDIO@@running",
        "@@ROUTE@@default via 192.168.1.1 dev wlan0 proto dhcp metric 600",
        "@@DNS@@nameserver 192.168.1.1",
        "@@GAMESCOPE@@/usr/bin/gamescope",
        "@@GAMESCOPE_RUN@@0",
        "@@DF@@/dev/nvme0n1p8 61052928 40000000 20000000 67% /home",
        "@@SUDO_NOPASS@@1",
    ]
)

PROBLEM_OUTPUT = "\n".join(
    [
        "@@SSH_ACTIVE@@failed",
        "@@STEAM@@stopped",
        "@@DECKY_BIN@@1",
        "@@DECKY_ACTIVE@@failed",
        "@@AUDIO@@stopped",
        "@@ROUTE@@",
        "@@DNS@@",
        "@@GAMESCOPE@@",
        "@@GAMESCOPE_RUN@@0",
        "@@DF@@/dev/nvme0n1p8 61052928 60000000 500000 99% /home",
        "@@SUDO_NOPASS@@0",
    ]
)


class DoctorCoreTests(unittest.TestCase):
    def test_catalog(self) -> None:
        specs = list_checks()
        self.assertEqual([s.key for s in specs], EXPECTED_KEYS)
        self.assertEqual(list(CHECKS), specs)
        for spec in specs:
            self.assertIsInstance(spec, DoctorCheckSpec)
            self.assertTrue(spec.title and spec.description)
            self.assertIn(spec.severity, ("critical", "warning", "info"))
            if spec.key in FIX_COMMANDS:
                self.assertTrue(spec.fix_title, spec.key)
            else:
                self.assertEqual(spec.fix_title, "", spec.key)
        by_key = {s.key: s for s in specs}
        self.assertTrue(by_key["ssh_service"].needs_sudo)
        self.assertTrue(by_key["decky_loader"].needs_sudo)
        self.assertTrue(by_key["network"].needs_sudo)
        self.assertFalse(by_key["steam"].needs_sudo)
        self.assertFalse(by_key["audio_server"].needs_sudo)
        self.assertFalse(by_key["disk_space"].needs_sudo)
        self.assertFalse(by_key["gamescope"].needs_sudo)
        self.assertFalse(by_key["sudo_access"].needs_sudo)
        self.assertEqual(
            set(FIX_COMMANDS),
            {"ssh_service", "steam", "decky_loader", "audio_server", "network", "disk_space"},
        )
        self.assertEqual(set(FIX_TIMEOUTS), set(FIX_COMMANDS))
        # копия списка
        specs.pop()
        self.assertEqual(len(list_checks()), 8)
        self.assertEqual(get_check_spec(" SSH_SERVICE ").key, "ssh_service")
        with self.assertRaises(DoctorError):
            get_check_spec("nope")
        for key, command in FIX_COMMANDS.items():
            self.assertEqual(build_fix_command(key), command)
        for bad in ("gamescope", "sudo_access", "nope"):
            with self.assertRaises(DoctorError):
                build_fix_command(bad)
        self.assertIn("steam://open/games", STEAM_FIX_COMMAND)
        self.assertIn("systemctl --user restart pipewire", AUDIO_FIX_COMMAND)
        self.assertIn("systemctl restart plugin_loader.service", DECKY_FIX_COMMAND)
        self.assertIn("systemctl enable --now sshd", SSH_FIX_COMMAND)
        self.assertIn("nmcli networking on", NETWORK_FIX_COMMAND)
        self.assertIn("Steam/logs", DISK_CLEANUP_COMMAND)

    def test_command(self) -> None:
        cmd = build_checks_command()
        for needle in (
            "systemctl is-active sshd",
            "systemctl is-active ssh",
            "pgrep -x steam",
            "[s]teamwebhelper",
            "$HOME/homebrew/services/PluginLoader",
            "systemctl is-active plugin_loader.service",
            "pipewire",
            "pulseaudio",
            "ip route show default",
            "/etc/resolv.conf",
            "command -v gamescope",
            "pgrep -x gamescope",
            "df -Pk /home",
            "sudo -n true",
            "@@SSH_ACTIVE@@",
            "@@STEAM@@",
            "@@DECKY_BIN@@",
            "@@DECKY_ACTIVE@@",
            "@@AUDIO@@",
            "@@ROUTE@@",
            "@@DNS@@",
            "@@GAMESCOPE@@",
            "@@GAMESCOPE_RUN@@",
            "@@DF@@",
            "@@SUDO_NOPASS@@",
        ):
            self.assertIn(needle, cmd)

    def test_parse_healthy(self) -> None:
        checks = parse_checks_output(HEALTHY_OUTPUT)
        self.assertEqual([c.key for c in checks], EXPECTED_KEYS)
        for check in checks:
            self.assertIsInstance(check, DoctorCheck)
            self.assertEqual(check.status, "ok", (check.key, check.detail))
            self.assertFalse(check.fixable, check.key)
            self.assertTrue(check.detail, check.key)
            self.assertTrue(check.title and check.description)
        by_key = {c.key: c for c in checks}
        self.assertIn("SSH активна", by_key["ssh_service"].detail)
        self.assertIn("Steam запущен", by_key["steam"].detail)
        self.assertIn("PluginLoader активна", by_key["decky_loader"].detail)
        self.assertIn("DNS настроен", by_key["network"].detail)
        self.assertIn("gamescope установлен", by_key["gamescope"].detail)
        self.assertIn("не запущен", by_key["gamescope"].detail)
        self.assertIn("Свободно", by_key["disk_space"].detail)
        self.assertIn("без пароля", by_key["sudo_access"].detail)

    def test_parse_problems(self) -> None:
        checks = parse_checks_output(PROBLEM_OUTPUT)
        by_key = {c.key: c for c in checks}
        self.assertEqual(len(checks), 8)

        ssh = by_key["ssh_service"]
        self.assertEqual(ssh.status, "bad")
        self.assertTrue(ssh.fixable)
        self.assertTrue(ssh.needs_sudo)
        self.assertIn("failed", ssh.detail)

        steam = by_key["steam"]
        self.assertEqual(steam.status, "warn")
        self.assertTrue(steam.fixable)
        self.assertFalse(steam.needs_sudo)
        self.assertIn("не запущен", steam.detail)

        decky = by_key["decky_loader"]
        self.assertEqual(decky.status, "warn")
        self.assertTrue(decky.fixable)
        self.assertTrue(decky.needs_sudo)
        self.assertIn("PluginLoader", decky.detail)

        audio = by_key["audio_server"]
        self.assertEqual(audio.status, "warn")
        self.assertTrue(audio.fixable)
        self.assertIn("не запущен", audio.detail)

        network = by_key["network"]
        self.assertEqual(network.status, "bad")
        self.assertTrue(network.fixable)
        self.assertIn("маршрута", network.detail)
        self.assertIn("DNS", network.detail)

        gs = by_key["gamescope"]
        self.assertEqual(gs.status, "bad")
        self.assertFalse(gs.fixable)
        self.assertIn("не найден", gs.detail)

        disk = by_key["disk_space"]
        self.assertEqual(disk.status, "bad")
        self.assertTrue(disk.fixable)
        self.assertIn("диск почти заполнен", disk.detail)

        sudo = by_key["sudo_access"]
        self.assertEqual(sudo.status, "warn")
        self.assertFalse(sudo.fixable)
        self.assertIn("требует пароль", sudo.detail)

    def test_parse_partial_and_fail_safe(self) -> None:
        # пустой вывод и мусор не роняют парсер
        for raw in ("", None, "garbage\n@@BROKEN\n@@\n", 123):
            checks = parse_checks_output(raw)  # type: ignore[arg-type]
            self.assertEqual([c.key for c in checks], EXPECTED_KEYS)
            self.assertTrue(all(c.status == "warn" for c in checks), raw)
            self.assertTrue(all(not c.fixable for c in checks), raw)
            self.assertTrue(all(c.detail for c in checks), raw)

        by_key = lambda out: {c.key: c for c in parse_checks_output(out)}  # noqa: E731

        # Decky не установлен — не fixable
        decky_missing = by_key("@@DECKY_BIN@@0\n@@DECKY_ACTIVE@@inactive\n")["decky_loader"]
        self.assertEqual(decky_missing.status, "warn")
        self.assertFalse(decky_missing.fixable)
        self.assertIn("не установлен", decky_missing.detail)

        # Decky установлен, служба inactive → fixable
        decky_inactive = by_key("@@DECKY_BIN@@1\n@@DECKY_ACTIVE@@inactive\n")["decky_loader"]
        self.assertEqual(decky_inactive.status, "warn")
        self.assertTrue(decky_inactive.fixable)
        self.assertIn("не активна", decky_inactive.detail)

        # Decky активен, даже если маркер bin отсутствует
        decky_active = by_key("@@DECKY_ACTIVE@@active\n")["decky_loader"]
        self.assertEqual(decky_active.status, "ok")

        # Steam: разные варианты значения
        self.assertEqual(by_key("@@STEAM@@1\n")["steam"].status, "ok")
        self.assertEqual(by_key("@@STEAM@@stopped\n")["steam"].status, "warn")
        self.assertEqual(by_key("@@STEAM@@\n")["steam"].status, "warn")

        # Сеть: только маршрут / только DNS
        only_route = by_key("@@ROUTE@@default via 10.0.0.1 dev wlan0\n@@DNS@@\n")["network"]
        self.assertEqual(only_route.status, "warn")
        self.assertTrue(only_route.fixable)
        self.assertIn("DNS", only_route.detail)
        only_dns = by_key("@@ROUTE@@\n@@DNS@@nameserver 1.1.1.1\n")["network"]
        self.assertEqual(only_dns.status, "warn")
        self.assertTrue(only_dns.fixable)
        self.assertIn("маршрута", only_dns.detail)
        ok_net = by_key("@@ROUTE@@default via 10.0.0.1\n@@DNS@@nameserver 1.1.1.1\n")["network"]
        self.assertEqual(ok_net.status, "ok")
        self.assertFalse(ok_net.fixable)

        # Диск: мало места (3 ГБ) → warn; достаточно (10 ГБ) → ok; битый df → warn
        df_warn = by_key("@@DF@@/dev/sda 61052928 57000000 3145728 95% /home\n")["disk_space"]
        self.assertEqual(df_warn.status, "warn")
        self.assertTrue(df_warn.fixable)
        self.assertIn("мало", df_warn.detail)
        df_ok = by_key("@@DF@@/dev/sda 61052928 50000000 10485760 83% /home\n")["disk_space"]
        self.assertEqual(df_ok.status, "ok")
        self.assertFalse(df_ok.fixable)
        df_bad = by_key("@@DF@@not a df line\n")["disk_space"]
        self.assertEqual(df_bad.status, "warn")
        self.assertIn("Не удалось определить", df_bad.detail)

        # Gamescope установлен и запущен → ok
        gs_run = by_key("@@GAMESCOPE@@/usr/bin/gamescope\n@@GAMESCOPE_RUN@@1\n")["gamescope"]
        self.assertEqual(gs_run.status, "ok")
        self.assertIn("запущен", gs_run.detail)

        # SSH: активен через fallback-состояние reloading; пустое состояние → bad
        self.assertEqual(by_key("@@SSH_ACTIVE@@reloading\n")["ssh_service"].status, "ok")
        ssh_bad = by_key("@@SSH_ACTIVE@@\n")["ssh_service"]
        self.assertEqual(ssh_bad.status, "bad")
        self.assertTrue(ssh_bad.fixable)
        self.assertIn("не активна", ssh_bad.detail)

        # sudo без пароля
        sudo_ok = by_key("@@SUDO_NOPASS@@1\n")["sudo_access"]
        self.assertEqual(sudo_ok.status, "ok")
        self.assertFalse(sudo_ok.fixable)

        # CRLF и лишние пробелы
        crlf = parse_checks_output(HEALTHY_OUTPUT.replace("\n", "\r\n"))
        self.assertTrue(all(c.status == "ok" for c in crlf))

    def test_run_checks(self) -> None:
        ssh = RecordingSSH([CommandResult("", HEALTHY_OUTPUT, "", 0)])
        checks = run_checks(ssh)
        self.assertEqual(len(ssh.commands), 1)
        self.assertEqual(ssh.commands[0][0], build_checks_command())
        self.assertEqual(ssh.commands[0][1], 30.0)
        self.assertIsNone(ssh.commands[0][2])
        self.assertEqual(len(checks), 8)
        self.assertTrue(all(c.status == "ok" for c in checks))

        ssh_err = RecordingSSH([DeckSSHError("timeout")])
        with self.assertRaises(DeckSSHError):
            run_checks(ssh_err)

    def test_apply_fix(self) -> None:
        # исправления без sudo
        for key in ("steam", "audio_server", "disk_space"):
            ssh = RecordingSSH()
            res = apply_fix(ssh, key)
            self.assertEqual(res.exit_code, 0)
            self.assertEqual(len(ssh.commands), 1)
            command, timeout, stdin_text = ssh.commands[0]
            self.assertEqual(command, FIX_COMMANDS[key])
            self.assertEqual(timeout, FIX_TIMEOUTS[key])
            self.assertIsNone(stdin_text)
            self.assertNotIn("sudo", command)
            # переданный пароль для non-sudo игнорируется
            ssh2 = RecordingSSH()
            apply_fix(ssh2, key, sudo_password="pw")
            self.assertIsNone(ssh2.commands[0][2])

        # исправления с sudo: пароль идёт в stdin
        for key in ("ssh_service", "decky_loader", "network"):
            ssh = RecordingSSH()
            apply_fix(ssh, " " + key.upper() + " ", sudo_password="pw")
            command, timeout, stdin_text = ssh.commands[0]
            self.assertEqual(command, FIX_COMMANDS[key])
            self.assertEqual(timeout, FIX_TIMEOUTS[key])
            self.assertEqual(stdin_text, "pw\n")
            self.assertIn("sudo -S -p ''", command)

        # отсутствие/пустота sudo-пароля → CommandResult(exit_code=1) без SSH-вызова
        for key in ("ssh_service", "decky_loader", "network"):
            for pwd in (None, ""):
                ssh = RecordingSSH()
                res = apply_fix(ssh, key, sudo_password=pwd)
                self.assertEqual(res.exit_code, 1)
                self.assertIn("sudo", res.stderr.lower())
                self.assertEqual(res.command, FIX_COMMANDS[key])
                self.assertEqual(ssh.commands, [])

        # пароль с переводом строки → ошибка до SSH-вызова
        ssh_bad = RecordingSSH()
        with self.assertRaises(DoctorError):
            apply_fix(ssh_bad, "ssh_service", sudo_password="bad\npw")
        self.assertEqual(ssh_bad.commands, [])

        # неизвестный ключ и проверки без автоисправления
        ssh_none = RecordingSSH()
        for key in ("gamescope", "sudo_access", "nope", ""):
            with self.assertRaises(DoctorError):
                apply_fix(ssh_none, key, sudo_password="pw")
        self.assertEqual(ssh_none.commands, [])

        # код возврата и ошибки SSH пробрасываются
        ssh_fail = RecordingSSH([CommandResult("cmd", "", "fail", 2)])
        self.assertEqual(apply_fix(ssh_fail, "steam").exit_code, 2)
        ssh_err = RecordingSSH([DeckSSHError("down")])
        with self.assertRaises(DeckSSHError):
            apply_fix(ssh_err, "steam")

        self.assertTrue(doc.FIX_COMMANDS)
        self.assertIs(doc.CHECKS[0], get_check_spec("ssh_service"))


class DoctorDialogTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        try:
            from PySide6.QtWidgets import QApplication
        except Exception as exc:  # pragma: no cover
            raise unittest.SkipTest(f"PySide6 недоступен: {exc}")
        cls.app = QApplication.instance() or QApplication(["deckdeck-doctor-test"])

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

    def _healthy(self):
        return parse_checks_output(HEALTHY_OUTPUT)

    def _problems(self):
        return parse_checks_output(PROBLEM_OUTPUT)

    def test_catalog_style_and_initial_check(self) -> None:
        from steamdeck_manager.gui import doctor_dialog as dd
        from steamdeck_manager.gui.theme import icon_path

        host = self._host()
        dlg = dd.DoctorDialog(None, host)
        self.addCleanup(dlg.deleteLater)
        self.assertEqual(len(dlg._rows), 8)
        self.assertEqual(set(dlg._rows), set(EXPECTED_KEYS))
        self.assertEqual(set(dd._CHECK_STYLE), set(EXPECTED_KEYS))
        for icon_name, _accent in dd._CHECK_STYLE.values():
            self.assertIsNotNone(icon_path(icon_name), icon_name)
        self.assertEqual(host._calls[0]["name"], "doctor-checks")
        self.assertIn("Проверяется", dlg._rows["ssh_service"]["chip"]._text)
        self.assertFalse(dlg.btn_refresh.isEnabled())
        self.assertTrue(dlg.progress.isVisibleTo(dlg))
        for row in dlg._rows.values():
            self.assertTrue(row["btn_fix"].isHidden())

        call = host._calls[0]
        ssh = RecordingSSH([CommandResult("cmd", HEALTHY_OUTPUT, "", 0)])
        checks = call["fn"](ssh, None)
        self.assertEqual(ssh.commands[0][0], build_checks_command())
        call["on_ok"](checks)
        self.assertTrue(dlg.btn_refresh.isEnabled())
        self.assertFalse(dlg.progress.isVisibleTo(dlg))
        for key, row in dlg._rows.items():
            self.assertIn("В порядке", row["chip"]._text, key)
            self.assertTrue(row["btn_fix"].isHidden(), key)
        self.assertIn("проблем не найдено", dlg.status_label.text())

    def test_problem_render(self) -> None:
        from steamdeck_manager.gui import doctor_dialog as dd

        host = self._host()
        dlg = dd.DoctorDialog(None, host)
        self.addCleanup(dlg.deleteLater)
        dlg._on_checks(dlg._check_seq, self._problems())
        rows = dlg._rows
        self.assertIn("Проблема", rows["ssh_service"]["chip"]._text)
        self.assertIn("Внимание", rows["steam"]["chip"]._text)
        self.assertIn("Проблема", rows["network"]["chip"]._text)
        self.assertIn("Проблема", rows["disk_space"]["chip"]._text)
        self.assertIn("Внимание", rows["sudo_access"]["chip"]._text)
        for key in ("ssh_service", "steam", "decky_loader", "audio_server", "network", "disk_space"):
            self.assertFalse(rows[key]["btn_fix"].isHidden(), key)
            self.assertTrue(rows[key]["btn_fix"].isEnabled(), key)
            self.assertIn("Исправление:", rows[key]["detail"].text(), key)
        for key in ("gamescope", "sudo_access"):
            self.assertTrue(rows[key]["btn_fix"].isHidden(), key)
            self.assertIn("недоступно", rows[key]["detail"].text(), key)
        self.assertIn("SSH", rows["ssh_service"]["detail"].text())
        self.assertIn("sudo-пароль", rows["ssh_service"]["detail"].text())
        self.assertIn("критичных", dlg.status_label.text())
        self.assertIn("Проверено в", dlg.status_label.text())

    def test_fix_flow_success_and_failure(self) -> None:
        from steamdeck_manager.gui import doctor_dialog as dd

        host = self._host()
        dlg = dd.DoctorDialog(None, host)
        self.addCleanup(dlg.deleteLater)
        checks = self._problems()
        by_key = {c.key: c for c in checks}
        dlg._on_checks(dlg._check_seq, checks)
        host._calls.clear()
        host.confirm.reset_mock()

        dlg._fix(by_key["ssh_service"])
        host.confirm.assert_called_once()
        self.assertIn("sudo-пароль", host.confirm.call_args[0][1])
        apply_calls = [c for c in host._calls if c["name"] == "doctor-fix"]
        self.assertEqual(len(apply_calls), 1)
        self.assertEqual(dlg._busy, "ssh_service")
        self.assertIn("Исправление", dlg._rows["ssh_service"]["chip"]._text)
        ssh = RecordingSSH([CommandResult("cmd", "", "", 0)])
        result = apply_calls[0]["fn"](ssh, None)
        self.assertEqual(ssh.commands[0][0], SSH_FIX_COMMAND)
        self.assertEqual(ssh.commands[0][2], "pw\n")
        apply_calls[0]["on_ok"](result)
        self.assertIsNone(dlg._busy)
        host.msg_info.assert_called_once()
        self.assertIn("Исправление выполнено", host.msg_info.call_args[0][1])
        check_calls = [c for c in host._calls if c["name"] == "doctor-checks"]
        self.assertEqual(len(check_calls), 1)

        # ошибка выполнения: лог с подробностями, модалка без сырого stderr
        dlg._on_checks(dlg._check_seq, self._healthy())
        dlg._on_checks(dlg._check_seq, checks)
        host._calls.clear()
        host.msg_error.reset_mock()
        host.msg_info.reset_mock()
        dlg._fix(by_key["steam"])
        apply_call = [c for c in host._calls if c["name"] == "doctor-fix"][0]
        ssh2 = RecordingSSH()
        apply_call["fn"](ssh2, None)
        self.assertEqual(ssh2.commands[0][0], STEAM_FIX_COMMAND)
        self.assertIsNone(ssh2.commands[0][2])
        apply_call["on_ok"](CommandResult("cmd", "", "permission denied by sudo", 1))
        self.assertIsNone(dlg._busy)
        host.msg_error.assert_called_once()
        self.assertNotIn("permission denied", host.msg_error.call_args[0][1].lower())
        self.assertIn("логе", host.msg_error.call_args[0][1].lower())
        self.assertIn("permission denied", dlg.log_view.toPlainText().lower())
        self.assertTrue(dlg.log_view.isVisibleTo(dlg))
        self.assertTrue(dlg.btn_log_toggle.isVisibleTo(dlg))

        # SSH-ошибка (on_err)
        dlg._on_checks(dlg._check_seq, checks)
        host._calls.clear()
        host.msg_error.reset_mock()
        dlg._fix(by_key["audio_server"])
        err_call = [c for c in host._calls if c["name"] == "doctor-fix"][0]
        err_call["on_err"]("ssh down")
        self.assertIsNone(dlg._busy)
        host.msg_error.assert_called_once()
        self.assertIn("ssh down", dlg.log_view.toPlainText())
        self.assertFalse([c for c in host._calls if c["name"] == "doctor-checks"][1:])

    def test_fix_guards_confirm_sudo_and_nonfixable(self) -> None:
        from steamdeck_manager.gui import doctor_dialog as dd

        host = self._host()
        dlg = dd.DoctorDialog(None, host)
        self.addCleanup(dlg.deleteLater)
        checks = self._problems()
        by_key = {c.key: c for c in checks}
        dlg._on_checks(dlg._check_seq, checks)

        # отмена подтверждения
        host._calls.clear()
        host.confirm.return_value = False
        dlg._fix(by_key["steam"])
        self.assertEqual([c for c in host._calls if c["name"] == "doctor-fix"], [])
        self.assertIsNone(dlg._busy)

        # пустой sudo-пароль → исправление не стартует
        host.confirm.return_value = True
        host.current_sudo_password = mock.Mock(return_value=None)
        with mock.patch.object(dd, "ask_password", return_value="") as ask:
            dlg._fix(by_key["ssh_service"])
            ask.assert_called_once()
        self.assertEqual([c for c in host._calls if c["name"] == "doctor-fix"], [])
        self.assertIsNone(dlg._busy)

        # проверка без автоисправления игнорируется
        host._calls.clear()
        dlg._fix(by_key["gamescope"])
        dlg._fix(by_key["sudo_access"])
        self.assertEqual(host._calls, [])
        self.assertIsNone(dlg._busy)

    def test_disconnected_error_and_reconnect(self) -> None:
        from steamdeck_manager.gui import doctor_dialog as dd

        host = self._host()
        host.connected = False
        dlg = dd.DoctorDialog(None, host)
        self.addCleanup(dlg.deleteLater)
        self.assertEqual(host._calls, [])
        self.assertIn("Нет подключения", dlg.status_label.text())
        for row in dlg._rows.values():
            self.assertIn("Не проверено", row["chip"]._text)

        host2 = self._host()
        dlg2 = dd.DoctorDialog(None, host2)
        self.addCleanup(dlg2.deleteLater)
        dlg2._on_checks_err(dlg2._check_seq, "ssh down")
        self.assertIn("Не удалось выполнить диагностику", dlg2.status_label.text())
        self.assertTrue(dlg2.btn_refresh.isEnabled())
        self.assertFalse(dlg2.progress.isVisibleTo(dlg2))
        for row in dlg2._rows.values():
            self.assertIn("Не проверено", row["chip"]._text)

        # потеря связи во время исправления
        dlg2._on_checks(dlg2._check_seq, self._problems())
        dlg2._busy = "steam"
        host2.connected = False
        dlg2._on_conn_tick()
        self.assertIsNone(dlg2._busy)
        self.assertIn("потеряно", dlg2.status_label.text())
        self.assertFalse(dlg2.progress.isVisibleTo(dlg2))
        for row in dlg2._rows.values():
            self.assertIn("Не проверено", row["chip"]._text)
        # переподключение запускает проверку заново
        host2._calls.clear()
        host2.connected = True
        dlg2._on_conn_tick()
        self.assertEqual(host2._calls[-1]["name"], "doctor-checks")


if __name__ == "__main__":
    unittest.main()
