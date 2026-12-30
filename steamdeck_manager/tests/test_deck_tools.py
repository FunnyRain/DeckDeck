"""Unit-тесты каталога инструментов Deck (core.deck_tools + диалог)."""

from __future__ import annotations

import os
import unittest
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from steamdeck_manager.core import (
    CommandResult,
    DeckSSHError,
    DeckTool,
    DeckToolStatus,
    DeckToolsError,
    build_detect_command,
    build_install_command,
    detect_tools,
    get_tool,
    install_tool,
    list_tools,
    parse_detect_output,
)
from steamdeck_manager.core import deck_tools as dt
from steamdeck_manager.tests.fakes import RecordingSSH


class DeckToolsCoreTests(unittest.TestCase):
    def test_catalog(self) -> None:
        tools = list_tools()
        self.assertEqual([t.key for t in tools], ["decky", "emudeck", "cryoutilities", "flatseal"])
        self.assertEqual([t.key for t in dt.TOOLS], [t.key for t in tools])
        for tool in tools:
            self.assertIsInstance(tool, DeckTool)
            self.assertTrue(tool.name and tool.description and tool.note)
            self.assertTrue(tool.url.startswith("https://"))
        by_key = {t.key: t for t in tools}
        self.assertTrue(by_key["decky"].unattended and by_key["decky"].needs_sudo)
        self.assertTrue(by_key["flatseal"].unattended and by_key["flatseal"].needs_sudo)
        self.assertFalse(by_key["emudeck"].unattended or by_key["emudeck"].needs_desktop is False)
        self.assertFalse(by_key["cryoutilities"].unattended)
        self.assertTrue(by_key["cryoutilities"].needs_desktop)
        # list_tools возвращает копию
        tools.pop()
        self.assertEqual(len(list_tools()), 4)
        self.assertEqual(get_tool(" Flatseal ").key, "flatseal")
        with self.assertRaises(DeckToolsError):
            get_tool("nope")

    def test_detect_command_and_parser(self) -> None:
        cmd = build_detect_command()
        for needle in (
            "flatpak list --app --columns=application,version",
            "$HOME/homebrew/services/PluginLoader",
            ".loader.version",
            "$HOME/homebrew/plugins",
            "$HOME/.cryo_utilities/cryo_utilities",
            "$HOME/.config/EmuDeck",
            "$HOME/Emulation",
            "$HOME/Applications/EmuDeck.AppImage",
        ):
            self.assertIn(needle, cmd)

        out = "\r\n".join([
            "@@FLATPAK@@/usr/bin/flatpak",
            "@@APP@@com.github.tchx84.Flatseal\t2.4.1",
            "@@APP@@org.mozilla.firefox\t130.0",
            "@@DECKY_BIN@@1",
            "@@DECKY_VER@@3.1.2",
            "@@DECKY_PLUGINS@@4",
            "@@CRYO_BIN@@1",
            "@@EMUDECK_CFG@@1",
            "@@EMUDECK_DIR@@1",
            "@@EMUDECK_APP@@1",
            "garbage",
            "@@UNKNOWN@@x",
        ])
        statuses = parse_detect_output(out)
        self.assertEqual([s.key for s in statuses], ["decky", "emudeck", "cryoutilities", "flatseal"])
        by_key = {s.key: s for s in statuses}
        self.assertTrue(by_key["decky"].installed)
        self.assertEqual(by_key["decky"].version, "3.1.2")
        self.assertIn("3.1.2", by_key["decky"].detail)
        self.assertIn("плагинов: 4", by_key["decky"].detail)
        self.assertTrue(by_key["emudeck"].installed)
        self.assertIn("~/.config/EmuDeck", by_key["emudeck"].detail)
        self.assertTrue(by_key["cryoutilities"].installed)
        self.assertTrue(by_key["flatseal"].installed)
        self.assertEqual(by_key["flatseal"].version, "2.4.1")
        self.assertIn("2.4.1", by_key["flatseal"].detail)

        empty = parse_detect_output("")
        self.assertTrue(all(not s.installed for s in empty))
        self.assertTrue(all(isinstance(s, DeckToolStatus) for s in empty))
        self.assertTrue(all(not s.installed for s in parse_detect_output(None)))  # type: ignore[arg-type]
        only_cfg = {s.key: s for s in parse_detect_output("@@EMUDECK_CFG@@1\n")}
        self.assertTrue(only_cfg["emudeck"].installed)
        self.assertFalse(only_cfg["decky"].installed)
        # одна папка ~/Emulation без конфига/AppImage не считается установленным EmuDeck
        only_dir = {s.key: s for s in parse_detect_output("@@EMUDECK_DIR@@1\n")}
        self.assertFalse(only_dir["emudeck"].installed)
        self.assertEqual(only_dir["emudeck"].detail, "")

    def test_detect_tools_single_exec(self) -> None:
        ssh = RecordingSSH([CommandResult("", "@@DECKY_BIN@@1\n", "", 0)])
        statuses = detect_tools(ssh)
        self.assertEqual(len(ssh.commands), 1)
        self.assertEqual(ssh.commands[0][0], build_detect_command())
        self.assertEqual(ssh.commands[0][1], 30.0)
        self.assertTrue({s.key: s for s in statuses}["decky"].installed)
        ssh_err = RecordingSSH([DeckSSHError("timeout")])
        with self.assertRaises(DeckSSHError):
            detect_tools(ssh_err)

    def test_install_commands_and_install_tool(self) -> None:
        self.assertIn("flatpak install -y --noninteractive flathub com.github.tchx84.Flatseal", build_install_command("flatseal"))
        self.assertIn("sudo -S -p ''", build_install_command("flatseal"))
        decky = build_install_command("decky")
        self.assertIn("install_release.sh", decky)
        self.assertIn("--proto \"=https\"", decky)
        self.assertIn("mktemp /tmp/deckdeck-decky.XXXXXX.sh", decky)
        self.assertIn("sudo -S -p '' sh -c", decky)
        self.assertNotIn("/tmp/deckdeck-decky-install.sh", decky)
        for key in ("emudeck", "cryoutilities", "nope"):
            with self.assertRaises(DeckToolsError):
                build_install_command(key)

        ssh = RecordingSSH([CommandResult("", "ok", "", 0)])
        res = install_tool(ssh, "flatseal", sudo_password="secret")
        self.assertEqual(res.exit_code, 0)
        self.assertEqual(ssh.commands[0][0], build_install_command("flatseal"))
        self.assertEqual(ssh.commands[0][1], 900.0)
        self.assertEqual(ssh.commands[0][2], "secret\n")

        ssh2 = RecordingSSH([CommandResult("", "", "fail", 1)])
        res2 = install_tool(ssh2, "decky", sudo_password=None)
        self.assertEqual(res2.exit_code, 1)
        self.assertEqual(ssh2.commands[0][1], 600.0)
        # пустой пароль → пустая строка + перевод строки (sudo падает сразу, не висит)
        self.assertEqual(ssh2.commands[0][2], "\n")
        ssh2b = RecordingSSH([CommandResult("", "", "fail", 1)])
        install_tool(ssh2b, "flatseal", sudo_password="")
        self.assertEqual(ssh2b.commands[0][2], "\n")

        ssh4 = RecordingSSH()
        for key in ("emudeck", "cryoutilities", "nope"):
            with self.assertRaises(DeckToolsError):
                install_tool(ssh4, key, sudo_password="x")
        self.assertEqual(ssh4.commands, [])


class DeckToolsDialogTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        try:
            from PySide6.QtWidgets import QApplication
        except Exception as exc:  # pragma: no cover
            raise unittest.SkipTest(f"PySide6 недоступен: {exc}")
        cls.app = QApplication.instance() or QApplication(["deckdeck-deck-tools-test"])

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

    def test_dialog_detect_and_render(self) -> None:
        from steamdeck_manager.gui.deck_tools_dialog import DeckToolsDialog

        host = self._host()
        dlg = DeckToolsDialog(None, host)
        self.addCleanup(dlg.deleteLater)
        self.assertEqual(len(dlg._rows), 4)
        self.assertEqual(host._calls[0]["name"], "deck-tools-detect")
        statuses = [
            DeckToolStatus(key="decky", installed=True, version="3.1.2", detail="версия 3.1.2 · плагинов: 2"),
            DeckToolStatus(key="emudeck", installed=False),
            DeckToolStatus(key="cryoutilities", installed=False),
            DeckToolStatus(key="flatseal", installed=False),
        ]
        dlg._on_detect(dlg._detect_seq, statuses)
        rows = dlg._rows
        self.assertIn("Установлен", rows["decky"]["chip"]._text)
        self.assertTrue(rows["decky"]["btn_install"].isHidden())
        self.assertIn("Не установлен", rows["flatseal"]["chip"]._text)
        self.assertFalse(rows["flatseal"]["btn_install"].isHidden())
        self.assertTrue(rows["flatseal"]["btn_install"].isVisible() or not rows["flatseal"]["btn_install"].isHidden())
        self.assertEqual(rows["flatseal"]["btn_install"].text(), "Установить")
        self.assertEqual(rows["emudeck"]["btn_install"].text(), "Открыть инструкцию")
        self.assertEqual(rows["emudeck"]["btn_install"].objectName(), "")

    def test_dialog_install_flatseal_flow(self) -> None:
        from steamdeck_manager.core import CommandResult
        from steamdeck_manager.gui.deck_tools_dialog import DeckToolsDialog

        host = self._host()
        dlg = DeckToolsDialog(None, host)
        self.addCleanup(dlg.deleteLater)
        statuses = [DeckToolStatus(key=t.key, installed=False) for t in list_tools()]
        dlg._on_detect(dlg._detect_seq, statuses)
        host._calls.clear()
        tool = get_tool("flatseal")
        dlg._install(tool)
        host.confirm.assert_called_once()
        install_calls = [c for c in host._calls if c["name"] == "deck-tools-install"]
        self.assertEqual(len(install_calls), 1)
        self.assertEqual(dlg._busy, "flatseal")
        # эмуляция успешного выполнения
        install_calls[0]["on_ok"](CommandResult("cmd", "installed ok", "", 0))
        host.msg_info.assert_called_once()
        detect_calls = [c for c in host._calls if c["name"] == "deck-tools-detect"]
        self.assertEqual(len(detect_calls), 1)
        # ошибка установки
        host._calls.clear()
        dlg._busy = None
        dlg._install(get_tool("decky"))
        err_call = [c for c in host._calls if c["name"] == "deck-tools-install"][0]
        err_call["on_ok"](CommandResult("cmd", "", "sudo: no password", 1))
        host.msg_error.assert_called_once()
        # сырой stderr — в разворачиваемом логе, а не в модалке
        self.assertIn("sudo", dlg.log_view.toPlainText().lower())
        self.assertNotIn("sudo", host.msg_error.call_args[0][1].lower())
        self.assertIn("логе", host.msg_error.call_args[0][1].lower())
        self.assertTrue(dlg.log_view.isVisibleTo(dlg))
        self.assertTrue(dlg.btn_log_toggle.isVisibleTo(dlg))

    def test_manual_tool_opens_site(self) -> None:
        from steamdeck_manager.gui import deck_tools_dialog as dtd

        host = self._host()
        dlg = dtd.DeckToolsDialog(None, host)
        self.addCleanup(dlg.deleteLater)
        dlg._on_detect(dlg._detect_seq, [DeckToolStatus(key=t.key, installed=False) for t in list_tools()])
        host._calls.clear()
        with mock.patch.object(dtd.QDesktopServices, "openUrl") as open_url:
            dlg._on_install_clicked(get_tool("emudeck"))
            open_url.assert_called_once()
        self.assertFalse([c for c in host._calls if c["name"] == "deck-tools-install"])

    def test_dialog_disconnected(self) -> None:
        from steamdeck_manager.gui.deck_tools_dialog import DeckToolsDialog

        host = self._host()
        host.connected = False
        dlg = DeckToolsDialog(None, host)
        self.addCleanup(dlg.deleteLater)
        self.assertIn("Нет подключения", dlg.status_label.text())
        self.assertEqual(host._calls, [])

    def test_empty_sudo_password_does_not_start_install(self) -> None:
        from steamdeck_manager.gui import deck_tools_dialog as dtd

        host = self._host()
        host.current_sudo_password = mock.Mock(return_value=None)
        dlg = dtd.DeckToolsDialog(None, host)
        self.addCleanup(dlg.deleteLater)
        dlg._on_detect(dlg._detect_seq, [DeckToolStatus(key=t.key, installed=False) for t in list_tools()])
        host._calls.clear()
        with mock.patch.object(dtd, "ask_password", return_value=""):
            dlg._install(get_tool("flatseal"))
        self.assertEqual([c for c in host._calls if c["name"] == "deck-tools-install"], [])
        self.assertIsNone(dlg._busy)

    def test_connection_loss_resets_busy_and_detect_error_renders(self) -> None:
        from steamdeck_manager.core import CommandResult
        from steamdeck_manager.gui.deck_tools_dialog import DeckToolsDialog

        host = self._host()
        dlg = DeckToolsDialog(None, host)
        self.addCleanup(dlg.deleteLater)
        # ошибка проверки: чипы не должны оставаться «Проверяется…»
        dlg._on_detect_err(dlg._detect_seq, "ssh down")
        self.assertIn("Не проверено", dlg._rows["flatseal"]["chip"]._text)
        self.assertFalse(dlg._rows["flatseal"]["btn_install"].isEnabled())
        # потеря связи во время установки
        dlg._on_detect(dlg._detect_seq, [DeckToolStatus(key=t.key, installed=False) for t in list_tools()])
        dlg._busy = "flatseal"
        host.connected = False
        dlg._on_conn_tick()
        self.assertIsNone(dlg._busy)
        self.assertIn("потеряно", dlg.status_label.text())
        self.assertFalse(dlg.progress.isVisible())
        # переподключение запускает проверку заново
        host._calls.clear()
        host.connected = True
        dlg._on_conn_tick()
        self.assertEqual(host._calls[-1]["name"], "deck-tools-detect")


if __name__ == "__main__":
    unittest.main()
