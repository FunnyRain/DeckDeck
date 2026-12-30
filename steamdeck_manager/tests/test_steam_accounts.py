"""Unit-тесты core.steam_accounts и диалога «Аккаунты Steam» (без сети)."""

from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest import mock

from steamdeck_manager.core.steam_accounts import (
    STEAMID64_BASE,
    SteamAccount,
    SteamAccountsError,
    list_steam_accounts,
    loginusers_path,
    logout_steam_account,
    parse_loginusers,
    pick_active_account,
    render_loginusers,
    steamid64_to_account_id,
    switch_steam_account,
)
from steamdeck_manager.tests.test_core import FakeSFTP

SID_DECK = str(STEAMID64_BASE + 12345678)
SID_ALT = str(STEAMID64_BASE + 98765432)
LOGINUSERS_PATH = "/home/deck/.local/share/Steam/config/loginusers.vdf"

LOGINUSERS_VDF = '''"users"
{
\t"76561197972611406"
\t{
\t\t"AccountName"\t\t"deck"
\t\t"PersonaName"\t\t"Deck Master"
\t\t"RememberPassword"\t\t"1"
\t\t"MostRecent"\t\t"1"
\t\t"Timestamp"\t\t"1700000200"
\t\t"AutoLogin"\t\t"1"
\t}
\t"76561198059031160"
\t{
\t\t"AccountName"\t\t"alt_user"
\t\t"PersonaName"\t\t"Alt Persona"
\t\t"RememberPassword"\t\t"0"
\t\t"MostRecent"\t\t"0"
\t\t"Timestamp"\t\t"1600000100"
\t\t"AutoLogin"\t\t"0"
\t}
}
'''

LOGINUSERS_NO_KEYS = '''"users"
{
\t"76561197972611406"
\t{
\t\t"AccountName"\t\t"deck"
\t\t"PersonaName"\t\t"Deck Master"
\t\t"Timestamp"\t\t"1700000200"
\t}
\t"76561198059031160"
\t{
\t\t"AccountName"\t\t"alt_user"
\t\t"PersonaName"\t\t"Alt Persona"
\t\t"Timestamp"\t\t"1600000100"
\t}
}
'''


class _FakeSSH:
    """Минимальный SSH-объект для операций со Steam-аккаунтами (SFTP через FakeSFTP)."""

    def __init__(self, sftp: FakeSFTP, home: str = "/home/deck") -> None:
        self.sftp = sftp
        self.home = home

    def home_dir(self) -> str:
        return self.home

    def _get_sftp(self):
        return self.sftp


def _sftp_with_loginusers(text: str) -> FakeSFTP:
    sftp = FakeSFTP()
    sftp.add_file(LOGINUSERS_PATH, text.encode("utf-8"))
    return sftp


class ParseLoginusersTests(unittest.TestCase):
    def test_parse_accounts(self) -> None:
        accounts = parse_loginusers(LOGINUSERS_VDF)
        self.assertEqual(len(accounts), 2)
        deck = next(a for a in accounts if a.steamid64 == SID_DECK)
        alt = next(a for a in accounts if a.steamid64 == SID_ALT)
        self.assertEqual(deck.account_id, "12345678")
        self.assertEqual(alt.account_id, "98765432")
        self.assertEqual(deck.account_name, "deck")
        self.assertEqual(deck.persona_name, "Deck Master")
        self.assertEqual(deck.display_name, "Deck Master")
        self.assertTrue(deck.most_recent)
        self.assertTrue(deck.auto_login)
        self.assertTrue(deck.remember_password)
        self.assertEqual(deck.timestamp, 1700000200)
        self.assertTrue(deck.is_active)
        self.assertFalse(alt.most_recent)
        self.assertFalse(alt.auto_login)
        self.assertFalse(alt.remember_password)
        self.assertEqual(alt.display_name, "Alt Persona")
        self.assertFalse(alt.is_active)
        # Активный идёт первым.
        self.assertEqual(accounts[0].steamid64, SID_DECK)

    def test_steamid64_to_account_id(self) -> None:
        self.assertEqual(steamid64_to_account_id(SID_DECK), "12345678")
        self.assertEqual(steamid64_to_account_id(str(STEAMID64_BASE)), "")
        self.assertEqual(steamid64_to_account_id("abc"), "")
        self.assertEqual(steamid64_to_account_id(None), "")
        self.assertEqual(steamid64_to_account_id(True), "")

    def test_active_detection_fallbacks(self) -> None:
        # AutoLogin важнее MostRecent и Timestamp.
        a = SteamAccount(steamid64="1", auto_login=True, most_recent=False, timestamp=10)
        b = SteamAccount(steamid64="2", auto_login=False, most_recent=True, timestamp=999)
        self.assertIs(pick_active_account([b, a]), a)
        # Без AutoLogin — побеждает MostRecent.
        c = SteamAccount(steamid64="3", most_recent=True, timestamp=50)
        d = SteamAccount(steamid64="4", most_recent=False, timestamp=100)
        self.assertIs(pick_active_account([d, c]), c)
        # Без флагов — самый свежий Timestamp.
        e = SteamAccount(steamid64="5", timestamp=50)
        f = SteamAccount(steamid64="6", timestamp=100)
        self.assertIs(pick_active_account([e, f]), f)
        self.assertIsNone(pick_active_account([]))

    def test_parse_without_autologin_marks_most_recent_active(self) -> None:
        text = f'''"users"
{{
\t"{SID_DECK}"
\t{{
\t\t"AccountName"\t\t"deck"
\t\t"PersonaName"\t\t"Deck Master"
\t\t"MostRecent"\t\t"0"
\t\t"Timestamp"\t\t"1700000200"
\t\t"AutoLogin"\t\t"0"
\t}}
\t"{SID_ALT}"
\t{{
\t\t"AccountName"\t\t"alt_user"
\t\t"PersonaName"\t\t"Alt Persona"
\t\t"MostRecent"\t\t"1"
\t\t"Timestamp"\t\t"1600000100"
\t\t"AutoLogin"\t\t"0"
\t}}
}}
'''
        accounts = parse_loginusers(text)
        alt = next(a for a in accounts if a.steamid64 == SID_ALT)
        self.assertTrue(alt.is_active)
        self.assertFalse(alt.auto_login)

    def test_parse_without_flags_marks_newest_timestamp_active(self) -> None:
        text = f'''"users"
{{
\t"{SID_DECK}"
\t{{
\t\t"AccountName"\t\t"deck"
\t\t"Timestamp"\t\t"1600000100"
\t}}
\t"{SID_ALT}"
\t{{
\t\t"AccountName"\t\t"alt_user"
\t\t"Timestamp"\t\t"1700000200"
\t}}
}}
'''
        accounts = parse_loginusers(text)
        self.assertEqual(accounts[0].steamid64, SID_ALT)
        self.assertTrue(accounts[0].is_active)
        self.assertFalse(accounts[1].is_active)

    def test_empty_garbage_and_missing_users(self) -> None:
        self.assertEqual(parse_loginusers(""), [])
        self.assertEqual(parse_loginusers("   "), [])
        self.assertEqual(parse_loginusers("not a vdf {{{"), [])
        self.assertEqual(parse_loginusers('"users" { "abc" { "AutoLogin" "1" } }'), [])
        self.assertEqual(parse_loginusers('"other" { "76561197972611406" { "AutoLogin" "1" } }'), [])


class RenderLoginusersTests(unittest.TestCase):
    def test_switch_preserves_structure_and_sets_flags(self) -> None:
        new_text = render_loginusers(LOGINUSERS_VDF, SID_ALT)
        accounts = parse_loginusers(new_text)
        deck = next(a for a in accounts if a.steamid64 == SID_DECK)
        alt = next(a for a in accounts if a.steamid64 == SID_ALT)
        self.assertTrue(alt.is_active)
        self.assertTrue(alt.auto_login)
        self.assertTrue(alt.most_recent)
        self.assertFalse(deck.auto_login)
        self.assertFalse(deck.most_recent)
        # Остальные поля и форматирование не тронуты.
        self.assertEqual(deck.timestamp, 1700000200)
        self.assertEqual(alt.timestamp, 1600000100)
        self.assertTrue(deck.remember_password)
        self.assertFalse(alt.remember_password)
        self.assertEqual(deck.account_name, "deck")
        self.assertIn('"AccountName"\t\t"alt_user"', new_text)
        self.assertIn('"AutoLogin"\t\t"1"', new_text)
        self.assertTrue(new_text.startswith('"users"\n{\n'))
        # Повторное переключение обратно.
        back = render_loginusers(new_text, SID_DECK)
        self.assertTrue(
            next(a for a in parse_loginusers(back) if a.steamid64 == SID_DECK).is_active
        )

    def test_switch_adds_missing_keys(self) -> None:
        new_text = render_loginusers(LOGINUSERS_NO_KEYS, SID_DECK)
        accounts = {a.steamid64: a for a in parse_loginusers(new_text)}
        self.assertTrue(accounts[SID_DECK].auto_login)
        self.assertTrue(accounts[SID_DECK].most_recent)
        self.assertFalse(accounts[SID_ALT].auto_login)
        self.assertFalse(accounts[SID_ALT].most_recent)
        # Timestamp и имена на месте, ключи добавлены по одному разу.
        self.assertEqual(accounts[SID_ALT].timestamp, 1600000100)
        self.assertEqual(new_text.count('"AutoLogin"'), 2)
        self.assertEqual(new_text.count('"MostRecent"'), 2)

    def test_switch_unknown_account_raises(self) -> None:
        with self.assertRaises(SteamAccountsError):
            render_loginusers(LOGINUSERS_VDF, "76561190000000000")
        with self.assertRaises(SteamAccountsError):
            render_loginusers(LOGINUSERS_VDF, "")
        with self.assertRaises(SteamAccountsError):
            render_loginusers("", SID_DECK)
        with self.assertRaises(SteamAccountsError):
            render_loginusers('"users" { }', SID_DECK)

    def test_logout_all_and_target(self) -> None:
        all_out = render_loginusers(LOGINUSERS_VDF, logout=True)
        accounts = parse_loginusers(all_out)
        self.assertTrue(all(not a.auto_login for a in accounts))
        # MostRecent не меняется при выходе.
        deck = next(a for a in accounts if a.steamid64 == SID_DECK)
        self.assertTrue(deck.most_recent)
        self.assertEqual(deck.timestamp, 1700000200)

        target_out = render_loginusers(LOGINUSERS_VDF, SID_DECK, logout=True)
        deck2 = next(a for a in parse_loginusers(target_out) if a.steamid64 == SID_DECK)
        self.assertFalse(deck2.auto_login)
        self.assertTrue(deck2.most_recent)

        # Выход только из второго (у него AutoLogin и так 0) не трогает первый.
        other_out = render_loginusers(LOGINUSERS_VDF, SID_ALT, logout=True)
        deck3 = next(a for a in parse_loginusers(other_out) if a.steamid64 == SID_DECK)
        self.assertTrue(deck3.auto_login)

    def test_logout_unknown_target_raises(self) -> None:
        with self.assertRaises(SteamAccountsError):
            render_loginusers(LOGINUSERS_VDF, "76561190000000000", logout=True)
        with self.assertRaises(SteamAccountsError):
            render_loginusers("", logout=True)


class SftpAccountsTests(unittest.TestCase):
    def test_loginusers_path(self) -> None:
        ssh = _FakeSSH(FakeSFTP())
        self.assertEqual(loginusers_path(ssh), LOGINUSERS_PATH)

    def test_list_steam_accounts(self) -> None:
        ssh = _FakeSSH(_sftp_with_loginusers(LOGINUSERS_VDF))
        accounts = list_steam_accounts(ssh)
        self.assertEqual(len(accounts), 2)
        self.assertTrue(any(a.is_active for a in accounts))
        # Нет файла / нет SFTP → [] без исключений.
        self.assertEqual(list_steam_accounts(_FakeSSH(FakeSFTP())), [])
        self.assertEqual(list_steam_accounts(None), [])

    def test_switch_creates_backup_and_writes_atomically(self) -> None:
        sftp = _sftp_with_loginusers(LOGINUSERS_VDF)
        ssh = _FakeSSH(sftp)
        backup = switch_steam_account(ssh, SID_ALT)
        self.assertTrue(backup.startswith(LOGINUSERS_PATH + ".bak-"))
        self.assertIn(backup, sftp.files_data)
        # Резервная копия содержит исходный файл.
        self.assertEqual(sftp.files_data[backup].decode("utf-8"), LOGINUSERS_VDF)
        # Основной файл обновлён.
        new_text = sftp.files_data[LOGINUSERS_PATH].decode("utf-8")
        accounts = {a.steamid64: a for a in parse_loginusers(new_text)}
        self.assertTrue(accounts[SID_ALT].auto_login)
        self.assertTrue(accounts[SID_ALT].most_recent)
        self.assertFalse(accounts[SID_DECK].auto_login)
        self.assertFalse(accounts[SID_DECK].most_recent)
        # Временный файл не остался.
        self.assertNotIn(LOGINUSERS_PATH + ".ddtmp", sftp.files_data)
        # chmod применён к бэкапу и временному файлу (права сохраняются при rename).
        chmod_paths = [p for p, _mode in sftp.chmod_calls]
        self.assertIn(backup, chmod_paths)
        self.assertIn(LOGINUSERS_PATH + ".ddtmp", chmod_paths)
        self.assertEqual(sftp.entries[LOGINUSERS_PATH].st_mode & 0o777, 0o644)
        self.assertEqual(sftp.entries[backup].st_mode & 0o777, 0o644)

    def test_switch_second_backup_gets_unique_name(self) -> None:
        sftp = _sftp_with_loginusers(LOGINUSERS_VDF)
        ssh = _FakeSSH(sftp)
        first = switch_steam_account(ssh, SID_ALT)
        second = switch_steam_account(ssh, SID_DECK)
        self.assertNotEqual(first, second)
        self.assertTrue(second.startswith(LOGINUSERS_PATH + ".bak-"))
        self.assertEqual(len([p for p in sftp.files_data if ".bak-" in p]), 2)

    def test_switch_unknown_account_does_not_touch_files(self) -> None:
        sftp = _sftp_with_loginusers(LOGINUSERS_VDF)
        ssh = _FakeSSH(sftp)
        with self.assertRaises(SteamAccountsError):
            switch_steam_account(ssh, "76561190000000000")
        self.assertEqual(sftp.files_data[LOGINUSERS_PATH].decode("utf-8"), LOGINUSERS_VDF)
        self.assertEqual([p for p in sftp.files_data if ".bak-" in p], [])
        with self.assertRaises(SteamAccountsError):
            switch_steam_account(ssh, "not-a-steamid")

    def test_switch_missing_file_raises(self) -> None:
        ssh = _FakeSSH(FakeSFTP())
        with self.assertRaises(SteamAccountsError):
            switch_steam_account(ssh, SID_ALT)

    def test_logout_all_and_target(self) -> None:
        sftp = _sftp_with_loginusers(LOGINUSERS_VDF)
        ssh = _FakeSSH(sftp)
        backup = logout_steam_account(ssh)
        self.assertIn(backup, sftp.files_data)
        accounts = {a.steamid64: a for a in parse_loginusers(sftp.files_data[LOGINUSERS_PATH].decode("utf-8"))}
        self.assertFalse(accounts[SID_DECK].auto_login)
        self.assertTrue(accounts[SID_DECK].most_recent)
        self.assertFalse(accounts[SID_ALT].auto_login)

    def test_logout_target_only(self) -> None:
        sftp = _sftp_with_loginusers(LOGINUSERS_VDF)
        ssh = _FakeSSH(sftp)
        logout_steam_account(ssh, SID_ALT)  # у alt AutoLogin уже 0, deck не трогаем
        accounts = {a.steamid64: a for a in parse_loginusers(sftp.files_data[LOGINUSERS_PATH].decode("utf-8"))}
        self.assertTrue(accounts[SID_DECK].auto_login)
        self.assertFalse(accounts[SID_ALT].auto_login)

    def test_logout_unknown_target_raises_before_backup(self) -> None:
        sftp = _sftp_with_loginusers(LOGINUSERS_VDF)
        ssh = _FakeSSH(sftp)
        with self.assertRaises(SteamAccountsError):
            logout_steam_account(ssh, "76561190000000000")
        self.assertEqual([p for p in sftp.files_data if ".bak-" in p], [])


class SteamAccountsDialogTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        try:
            from PySide6.QtWidgets import QApplication
        except Exception as exc:  # pragma: no cover
            raise unittest.SkipTest(f"PySide6 недоступен: {exc}")
        cls.app = QApplication.instance() or QApplication(["deckdeck-steam-accounts-test"])

    def _host(self, connected: bool = True):
        calls = []

        def run_remote(name, fn, on_ok=None, on_err=None, auto_reconnect=True, use_lock=True):
            calls.append(
                {
                    "name": name,
                    "fn": fn,
                    "on_ok": on_ok,
                    "on_err": on_err,
                    "auto_reconnect": auto_reconnect,
                }
            )

        host = SimpleNamespace(
            connected=connected,
            run_remote=run_remote,
            confirm=mock.Mock(return_value=True),
            set_status=mock.Mock(),
            notify=mock.Mock(),
            msg_error=mock.Mock(),
            require_connection=mock.Mock(return_value=True),
            _calls=calls,
        )
        return host

    def test_dialog_loads_and_renders_accounts(self) -> None:
        from steamdeck_manager.gui.steam_accounts_dialog import SteamAccountsDialog

        host = self._host()
        dlg = SteamAccountsDialog(None, host)
        self.addCleanup(dlg._shutdown)
        self.addCleanup(dlg.deleteLater)
        self.assertEqual(len(host._calls), 1)
        self.assertEqual(host._calls[0]["name"], "steam-accounts-list")
        accounts = parse_loginusers(LOGINUSERS_VDF)
        dlg._on_accounts(dlg._seq, accounts)
        self.assertEqual(len(dlg._rows), 2)
        deck_row = next(r for r in dlg._rows if r["account"].steamid64 == SID_DECK)
        alt_row = next(r for r in dlg._rows if r["account"].steamid64 == SID_ALT)
        self.assertFalse(deck_row["btn_switch"].isEnabled())
        self.assertTrue(alt_row["btn_switch"].isEnabled())
        self.assertEqual(
            alt_row["btn_switch"].text(), "Сделать активным (перезапустить Steam)"
        )
        self.assertEqual(alt_row["btn_logout"].text(), "Выйти из аккаунта")
        self.assertIn("Профилей: 2", dlg.status_label.text())
        self.assertEqual(host._calls[0]["fn"](None, None), [])  # list_steam_accounts(None)

    def test_dialog_switch_confirm_and_ok(self) -> None:
        from steamdeck_manager.gui.steam_accounts_dialog import SteamAccountsDialog

        host = self._host()
        dlg = SteamAccountsDialog(None, host)
        self.addCleanup(dlg._shutdown)
        self.addCleanup(dlg.deleteLater)
        accounts = parse_loginusers(LOGINUSERS_VDF)
        dlg._on_accounts(dlg._seq, accounts)
        alt = next(a for a in accounts if a.steamid64 == SID_ALT)

        # Отмена подтверждения — удалённый вызов не запускается.
        host.confirm.return_value = False
        dlg._switch_account(alt)
        self.assertEqual(len(host._calls), 1)
        self.assertIsNone(dlg._busy)

        host.confirm.return_value = True
        dlg._switch_account(alt)
        self.assertEqual(len(host._calls), 2)
        self.assertEqual(host._calls[-1]["name"], "steam-accounts-switch")
        self.assertEqual(dlg._busy, f"switch:{SID_ALT}")
        deck_row = next(r for r in dlg._rows if r["account"].steamid64 == SID_DECK)
        self.assertFalse(deck_row["btn_switch"].isEnabled())

        backup = LOGINUSERS_PATH + ".bak-20260101-120000"
        dlg._on_switch_ok(dlg._seq, alt, backup)
        self.assertIsNone(dlg._busy)
        self.assertIn("Резервная копия", dlg.status_label.text())
        self.assertIn("loginusers.vdf.bak-20260101-120000", dlg.status_label.text())
        host.notify.assert_called()
        # После успеха список перечитывается.
        self.assertEqual(host._calls[-1]["name"], "steam-accounts-list")

    def test_dialog_logout_and_error(self) -> None:
        from steamdeck_manager.gui.steam_accounts_dialog import SteamAccountsDialog

        host = self._host()
        dlg = SteamAccountsDialog(None, host)
        self.addCleanup(dlg._shutdown)
        self.addCleanup(dlg.deleteLater)
        accounts = parse_loginusers(LOGINUSERS_VDF)
        dlg._on_accounts(dlg._seq, accounts)
        deck = next(a for a in accounts if a.steamid64 == SID_DECK)
        dlg._logout_account(deck)
        self.assertEqual(host._calls[-1]["name"], "steam-accounts-logout")
        seq = dlg._seq
        dlg._on_op_err(seq, "Выход из аккаунта Steam", "disk full")
        self.assertIsNone(dlg._busy)
        self.assertIn("disk full", dlg.status_label.text())
        host.msg_error.assert_called_once()
        alt_row = next(r for r in dlg._rows if r["account"].steamid64 == SID_ALT)
        deck_row = next(r for r in dlg._rows if r["account"].steamid64 == SID_DECK)
        self.assertTrue(alt_row["btn_switch"].isEnabled())
        self.assertFalse(deck_row["btn_switch"].isEnabled())

    def test_dialog_without_connection(self) -> None:
        from steamdeck_manager.gui.steam_accounts_dialog import SteamAccountsDialog

        host = self._host(connected=False)
        dlg = SteamAccountsDialog(None, host)
        self.addCleanup(dlg._shutdown)
        self.addCleanup(dlg.deleteLater)
        self.assertEqual(host._calls, [])
        self.assertEqual(dlg._rows, [])
        self.assertIn("Нет подключения", dlg.placeholder.text())


if __name__ == "__main__":
    unittest.main()
