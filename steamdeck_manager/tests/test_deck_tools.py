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
        expected_keys = [
            "decky",
            "emudeck",
            "cryoutilities",
            "flatseal",
            "lutris",
            "heroic",
            "moondeck",
            "chiaki",
            "protonup",
        ]
        self.assertEqual([t.key for t in tools], expected_keys)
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
        # Новые Flatpak-инструменты: автоматическая установка из Flathub с sudo
        flatpak_ids = {
            "flatseal": "com.github.tchx84.Flatseal",
            "lutris": "net.lutris.Lutris",
            "heroic": "com.heroicgameslauncher.hgl",
            "chiaki": "re.chiaki.Chiaki",
            "protonup": "net.davidotek.pupgui2",
        }
        for key, app_id in flatpak_ids.items():
            tool = by_key[key]
            self.assertEqual(tool.install_kind, "flatpak")
            self.assertTrue(tool.unattended)
            self.assertTrue(tool.needs_sudo)
            self.assertEqual(dt.FLATPAK_APP_IDS[key], app_id)
        moondeck = by_key["moondeck"]
        self.assertEqual(moondeck.install_kind, "manual")
        self.assertFalse(moondeck.unattended)
        self.assertFalse(moondeck.needs_sudo)
        self.assertIn("Decky", moondeck.note)
        self.assertIn("moondeck", moondeck.url.lower())
        # list_tools возвращает копию
        tools.pop()
        self.assertEqual(len(list_tools()), 9)
        self.assertEqual(get_tool(" Flatseal ").key, "flatseal")
        self.assertEqual(get_tool("MoonDeck").key, "moondeck")
        self.assertEqual(get_tool(" PROTONUP ").key, "protonup")
        with self.assertRaises(DeckToolsError):
            get_tool("nope")

    def test_detect_command_and_parser(self) -> None:
        cmd = build_detect_command()
        for needle in (
            "flatpak list --app --columns=application,version",
            "$HOME/homebrew/services/PluginLoader",
            ".loader.version",
            "$HOME/homebrew/plugins",
            "$HOME/homebrew/plugins/moondeck",
            "$HOME/homebrew/plugins/MoonDeck",
            "$HOME/.cryo_utilities/cryo_utilities",
            "$HOME/.config/EmuDeck",
            "$HOME/Emulation",
            "$HOME/Applications/EmuDeck.AppImage",
        ):
            self.assertIn(needle, cmd)

        out = "\r\n".join([
            "@@FLATPAK@@/usr/bin/flatpak",
            "@@APP@@com.github.tchx84.Flatseal\t2.4.1",
            "@@APP@@net.lutris.Lutris\t0.5.19",
            "@@APP@@com.heroicgameslauncher.hgl\t2.15.0",
            "@@APP@@re.chiaki.Chiaki\t2.2.0",
            "@@APP@@net.davidotek.pupgui2\t2.9.2",
            "@@APP@@org.mozilla.firefox\t130.0",
            "@@DECKY_BIN@@1",
            "@@DECKY_VER@@3.1.2",
            "@@DECKY_PLUGINS@@4",
            "@@MOONDECK_PLUGIN@@1",
            "@@CRYO_BIN@@1",
            "@@EMUDECK_CFG@@1",
            "@@EMUDECK_DIR@@1",
            "@@EMUDECK_APP@@1",
            "garbage",
            "@@UNKNOWN@@x",
        ])
        statuses = parse_detect_output(out)
        self.assertEqual(
            [s.key for s in statuses],
            [
                "decky",
                "emudeck",
                "cryoutilities",
                "flatseal",
                "lutris",
                "heroic",
                "moondeck",
                "chiaki",
                "protonup",
            ],
        )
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
        for key, app_id, version in (
            ("lutris", "net.lutris.Lutris", "0.5.19"),
            ("heroic", "com.heroicgameslauncher.hgl", "2.15.0"),
            ("chiaki", "re.chiaki.Chiaki", "2.2.0"),
            ("protonup", "net.davidotek.pupgui2", "2.9.2"),
        ):
            self.assertTrue(by_key[key].installed, key)
            self.assertEqual(by_key[key].version, version)
            self.assertIn(f"flatpak: {app_id} {version}", by_key[key].detail)
        self.assertTrue(by_key["moondeck"].installed)
        self.assertIn("MoonDeck", by_key["moondeck"].detail)

        empty = parse_detect_output("")
        self.assertEqual(len(empty), 9)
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
        # маркер MoonDeck без flatpak-приложений
        only_moon = {s.key: s for s in parse_detect_output("@@MOONDECK_PLUGIN@@1\n")}
        self.assertTrue(only_moon["moondeck"].installed)
        self.assertFalse(only_moon["lutris"].installed)
        self.assertFalse(only_moon["decky"].installed)
        # версия flatpak-приложения без версии не ломает детали
        no_ver = {s.key: s for s in parse_detect_output("@@APP@@re.chiaki.Chiaki\n")}
        self.assertTrue(no_ver["chiaki"].installed)
        self.assertEqual(no_ver["chiaki"].version, "")
        self.assertEqual(no_ver["chiaki"].detail, "flatpak: re.chiaki.Chiaki")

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
        flatpak_expected = {
            "lutris": "net.lutris.Lutris",
            "heroic": "com.heroicgameslauncher.hgl",
            "chiaki": "re.chiaki.Chiaki",
            "protonup": "net.davidotek.pupgui2",
        }
        for key, app_id in flatpak_expected.items():
            cmd = build_install_command(key)
            self.assertIn(
                f"sudo -S -p '' flatpak install -y --noninteractive flathub {app_id}", cmd
            )
        decky = build_install_command("decky")
        self.assertIn("install_release.sh", decky)
        self.assertIn("--proto \"=https\"", decky)
        self.assertIn("mktemp /tmp/deckdeck-decky.XXXXXX.sh", decky)
        self.assertIn("sudo -S -p '' sh -c", decky)
        self.assertNotIn("/tmp/deckdeck-decky-install.sh", decky)
        for key in ("emudeck", "cryoutilities", "moondeck", "nope"):
            with self.assertRaises(DeckToolsError):
                build_install_command(key)
        with self.assertRaises(DeckToolsError) as ctx:
            build_install_command("moondeck")
        self.assertIn("Decky", str(ctx.exception))

        ssh = RecordingSSH([CommandResult("", "ok", "", 0)])
        res = install_tool(ssh, "flatseal", sudo_password="secret")
        self.assertEqual(res.exit_code, 0)
        self.assertEqual(ssh.commands[0][0], build_install_command("flatseal"))
        self.assertEqual(ssh.commands[0][1], 900.0)
        self.assertEqual(ssh.commands[0][2], "secret\n")

        ssh_lutris = RecordingSSH([CommandResult("", "ok", "", 0)])
        res_lutris = install_tool(ssh_lutris, "lutris", sudo_password="pw")
        self.assertEqual(res_lutris.exit_code, 0)
        self.assertEqual(ssh_lutris.commands[0][0], build_install_command("lutris"))
        self.assertEqual(ssh_lutris.commands[0][1], 900.0)
        self.assertEqual(ssh_lutris.commands[0][2], "pw\n")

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
        for key in ("emudeck", "cryoutilities", "moondeck", "nope"):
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
        self.assertEqual(len(dlg._rows), 9)
        self.assertEqual(set(dlg._rows), {t.key for t in list_tools()})
        self.assertEqual(host._calls[0]["name"], "deck-tools-detect")
        # у каждого инструмента есть свой стиль и существующая SVG-иконка
        from steamdeck_manager.gui import deck_tools_dialog as dtd
        from steamdeck_manager.gui.theme import icon_path

        self.assertEqual(set(dtd._TOOL_STYLE), set(dlg._rows))
        for icon_name, _accent in dtd._TOOL_STYLE.values():
            self.assertIsNotNone(icon_path(icon_name), icon_name)
        statuses = [
            DeckToolStatus(key="decky", installed=True, version="3.1.2", detail="версия 3.1.2 · плагинов: 2"),
            DeckToolStatus(key="emudeck", installed=False),
            DeckToolStatus(key="cryoutilities", installed=False),
            DeckToolStatus(key="flatseal", installed=False),
            DeckToolStatus(key="lutris", installed=False),
            DeckToolStatus(key="heroic", installed=False),
            DeckToolStatus(key="moondeck", installed=False),
            DeckToolStatus(key="chiaki", installed=False),
            DeckToolStatus(key="protonup", installed=False),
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
        # новые Flatpak-инструменты ставятся кнопкой, MoonDeck — вручную
        for key in ("lutris", "heroic", "chiaki", "protonup"):
            self.assertEqual(rows[key]["btn_install"].text(), "Установить", key)
        self.assertEqual(rows["moondeck"]["btn_install"].text(), "Открыть инструкцию")
        self.assertIn("MoonDeck", rows["moondeck"]["meta"].text())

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

    def test_new_flatpak_install_and_moondeck_manual(self) -> None:
        from steamdeck_manager.core import CommandResult
        from steamdeck_manager.gui import deck_tools_dialog as dtd

        host = self._host()
        dlg = dtd.DeckToolsDialog(None, host)
        self.addCleanup(dlg.deleteLater)
        statuses = [DeckToolStatus(key=t.key, installed=False) for t in list_tools()]
        dlg._on_detect(dlg._detect_seq, statuses)
        host._calls.clear()
        dlg._install(get_tool("heroic"))
        confirm_text = host.confirm.call_args[0][1]
        self.assertIn("com.heroicgameslauncher.hgl", confirm_text)
        install_calls = [c for c in host._calls if c["name"] == "deck-tools-install"]
        self.assertEqual(len(install_calls), 1)
        ssh = RecordingSSH([CommandResult("cmd", "installed ok", "", 0)])
        result = install_calls[0]["fn"](ssh, None)
        self.assertEqual(result.exit_code, 0)
        self.assertIn("flatpak install -y --noninteractive flathub com.heroicgameslauncher.hgl", ssh.commands[0][0])
        self.assertEqual(ssh.commands[0][2], "pw\n")
        install_calls[0]["on_ok"](result)
        host.msg_info.assert_called_once()
        # MoonDeck — ручной плагин: открывает страницу, установка по SSH не запускается
        host._calls.clear()
        with mock.patch.object(dtd.QDesktopServices, "openUrl") as open_url:
            dlg._on_install_clicked(get_tool("moondeck"))
            open_url.assert_called_once()
            self.assertIn("moondeck", open_url.call_args[0][0].toString().lower())
        self.assertFalse([c for c in host._calls if c["name"] == "deck-tools-install"])


if __name__ == "__main__":
    unittest.main()
