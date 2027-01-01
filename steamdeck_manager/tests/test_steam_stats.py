"""Unit-тесты core.steam_stats и диалога «Статистика Steam» (без сети)."""

from __future__ import annotations

import os
import unittest
from types import SimpleNamespace
from unittest import mock

from steamdeck_manager.core import SteamGame
from steamdeck_manager.core.steam_accounts import STEAMID64_BASE
from steamdeck_manager.core.steam_stats import (
    AppPlaytime,
    SteamStats,
    fetch_steam_stats,
    format_hours,
    format_playtime,
    localconfig_path,
    parse_localconfig_playtime,
    summarize_playtime,
)
from steamdeck_manager.tests.test_core import FakeSFTP

STEAM_DIR = "/home/deck/.local/share/Steam"
USERDATA = f"{STEAM_DIR}/userdata"

LOCALCONFIG_VDF = '''"UserLocalConfigStore"
{
\t"Software"
\t{
\t\t"Valve"
\t\t{
\t\t\t"Steam"
\t\t\t{
\t\t\t\t"apps"
\t\t\t\t{
\t\t\t\t\t"620"
\t\t\t\t\t{
\t\t\t\t\t\t"LastPlayed"\t\t"1700000100"
\t\t\t\t\t\t"Playtime"\t\t"620"
\t\t\t\t\t\t"CloudLastSyncTime"\t\t"1700000200"
\t\t\t\t\t\t"CloudLastSyncState"\t\t"0"
\t\t\t\t\t\t"CloudLastMachineName"\t\t"deck"
\t\t\t\t\t}
\t\t\t\t\t"440"
\t\t\t\t\t{
\t\t\t\t\t\t"LastPlayed"\t\t"1700000300"
\t\t\t\t\t\t"Playtime"\t\t"10000"
\t\t\t\t\t}
\t\t\t\t\t"999"
\t\t\t\t\t{
\t\t\t\t\t\t"LastPlayed"\t\t"0"
\t\t\t\t\t\t"Playtime"\t\t"0"
\t\t\t\t\t}
\t\t\t\t\t"not_an_app"
\t\t\t\t\t{
\t\t\t\t\t\t"Playtime"\t\t"99999"
\t\t\t\t\t}
\t\t\t\t}
\t\t\t\t"friends"
\t\t\t\t{
\t\t\t\t\t"PersonaName"\t\t"Deck Master"
\t\t\t\t}
\t\t\t}
\t\t}
\t}
}
'''

LOGINUSERS_ACTIVE_12345 = f'''"users"
{{
\t"{STEAMID64_BASE + 12345}"
\t{{
\t\t"AccountName"\t\t"deck"
\t\t"PersonaName"\t\t"Deck Master"
\t\t"MostRecent"\t\t"1"
\t\t"Timestamp"\t\t"1700000000"
\t\t"AutoLogin"\t\t"1"
\t}}
}}
'''

LOGINUSERS_ACTIVE_999 = f'''"users"
{{
\t"{STEAMID64_BASE + 999}"
\t{{
\t\t"AccountName"\t\t"other"
\t\t"PersonaName"\t\t"Other"
\t\t"MostRecent"\t\t"1"
\t\t"Timestamp"\t\t"1700000500"
\t\t"AutoLogin"\t\t"1"
\t}}
}}
'''


class _FakeSSH:
    def __init__(self, sftp: FakeSFTP, home: str = "/home/deck") -> None:
        self.sftp = sftp
        self.home = home

    def home_dir(self) -> str:
        return self.home

    def _get_sftp(self):
        return self.sftp


def _make_sftp() -> FakeSFTP:
    sftp = FakeSFTP()
    for uid in ("12345", "999"):
        sftp.add_dir(f"{USERDATA}/{uid}")
        sftp.add_dir(f"{USERDATA}/{uid}/config")
    sftp.add_file(f"{STEAM_DIR}/config/loginusers.vdf", LOGINUSERS_ACTIVE_12345.encode("utf-8"))
    sftp.add_file(f"{USERDATA}/12345/config/localconfig.vdf", LOCALCONFIG_VDF.encode("utf-8"))
    sftp.add_file(
        f"{USERDATA}/999/config/localconfig.vdf",
        LOCALCONFIG_VDF.replace('"Playtime"\t\t"620"', '"Playtime"\t\t"5"').encode("utf-8"),
    )
    return sftp


class ParseLocalconfigTests(unittest.TestCase):
    def test_parse_entries_sorted_and_fields(self) -> None:
        entries = parse_localconfig_playtime(LOCALCONFIG_VDF)
        self.assertEqual([e.appid for e in entries], ["440", "620", "999"])
        portal = entries[1]
        self.assertEqual(portal.playtime_minutes, 620)
        self.assertEqual(portal.last_played, 1700000100)
        self.assertEqual(portal.cloud_last_sync, 1700000200)
        self.assertEqual(portal.cloud_sync_state, 0)
        self.assertEqual(portal.extra.get("CloudLastMachineName"), "deck")
        self.assertNotIn("Playtime", portal.extra)
        self.assertAlmostEqual(portal.playtime_hours, 10.33, places=2)
        self.assertEqual(entries[0].last_played, 1700000300)
        self.assertEqual(entries[0].cloud_last_sync, 0)
        self.assertEqual(entries[2].playtime_minutes, 0)

    def test_parse_empty_and_garbage(self) -> None:
        self.assertEqual(parse_localconfig_playtime(""), [])
        self.assertEqual(parse_localconfig_playtime("   "), [])
        self.assertEqual(parse_localconfig_playtime("garbage {{"), [])
        self.assertEqual(parse_localconfig_playtime('"UserLocalConfigStore" { "Software" { } }'), [])
        self.assertEqual(
            parse_localconfig_playtime('"Software" { "Valve" { "Steam" { "apps" { } } } }'), []
        )

    def test_parse_case_insensitive_sections(self) -> None:
        text = '''"userlocalconfigstore"
{
\t"software"
\t{
\t\t"valve"
\t\t{
\t\t\t"steam"
\t\t\t{
\t\t\t\t"apps"
\t\t\t\t{
\t\t\t\t\t"10"
\t\t\t\t\t{
\t\t\t\t\t\t"playtime"\t\t"90"
\t\t\t\t\t\t"lastplayed"\t\t"123"
\t\t\t\t\t}
\t\t\t\t}
\t\t\t}
\t\t}
\t}
}
'''
        entries = parse_localconfig_playtime(text)
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0].appid, "10")
        self.assertEqual(entries[0].playtime_minutes, 90)
        self.assertEqual(entries[0].last_played, 123)

    def test_parse_bad_numbers_become_zero(self) -> None:
        text = '''"Software" { "Valve" { "Steam" { "apps" {
            "77" { "Playtime" "abc" "LastPlayed" "-5" "CloudLastSyncTime" "1.5" }
        } } } }'''
        entries = parse_localconfig_playtime(text)
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0].playtime_minutes, 0)
        self.assertEqual(entries[0].last_played, 0)
        self.assertEqual(entries[0].cloud_last_sync, 1)


class SteamStatsSummaryTests(unittest.TestCase):
    def test_summary_properties(self) -> None:
        stats = summarize_playtime(parse_localconfig_playtime(LOCALCONFIG_VDF), account_id="12345", source_path="/x")
        self.assertEqual(stats.account_id, "12345")
        self.assertEqual(stats.source_path, "/x")
        self.assertEqual(stats.total_minutes, 10620)
        self.assertEqual(stats.total_hours, 177.0)
        self.assertEqual(stats.games_count, 2)
        self.assertEqual([e.appid for e in stats.top_games(2)], ["440", "620"])
        self.assertEqual([e.appid for e in stats.top_games(0)], [])
        self.assertEqual(len(stats.top_games(None)), 3)
        self.assertEqual([e.appid for e in stats.last_played_games(5)], ["440", "620"])
        self.assertEqual(stats.game_name("440", {"440": "Team Fortress 2"}), "Team Fortress 2")
        self.assertEqual(stats.game_name("440"), "AppID 440")

    def test_empty_stats(self) -> None:
        stats = SteamStats()
        self.assertEqual(stats.total_minutes, 0)
        self.assertEqual(stats.total_hours, 0.0)
        self.assertEqual(stats.games_count, 0)
        self.assertEqual(stats.top_games(), [])
        self.assertEqual(stats.last_played_games(), [])
        self.assertEqual(stats.profile_name(), "")
        self.assertEqual(stats.persona_name, "")
        self.assertEqual(stats.account_name, "")
        self.assertEqual(stats.steamid64, "")

    def test_profile_name_fallback_chain(self) -> None:
        self.assertEqual(SteamStats(account_id="12345").profile_name(), "12345")
        self.assertEqual(SteamStats(account_id="12345", account_name="deck").profile_name(), "deck")
        self.assertEqual(
            SteamStats(account_id="12345", account_name="deck", persona_name="Nick").profile_name(), "Nick"
        )

    def test_format_helpers(self) -> None:
        self.assertEqual(format_hours(0), "0.0 ч")
        self.assertEqual(format_hours(90), "1.5 ч")
        self.assertEqual(format_hours("bad"), "0.0 ч")
        self.assertEqual(format_playtime(0), "0 мин")
        self.assertEqual(format_playtime(45), "45 мин")
        self.assertEqual(format_playtime(60), "1 ч")
        self.assertEqual(format_playtime(125), "2 ч 5 мин")
        self.assertEqual(format_playtime(None), "0 мин")

    def test_localconfig_path(self) -> None:
        self.assertEqual(
            localconfig_path("/home/deck", "12345"),
            "/home/deck/.local/share/Steam/userdata/12345/config/localconfig.vdf",
        )


class FetchSteamStatsTests(unittest.TestCase):
    def test_fetch_uses_active_loginusers_profile(self) -> None:
        ssh = _FakeSSH(_make_sftp())
        stats = fetch_steam_stats(ssh)
        self.assertEqual(stats.account_id, "12345")
        self.assertEqual(stats.source_path, f"{USERDATA}/12345/config/localconfig.vdf")
        self.assertEqual(stats.total_minutes, 10620)
        self.assertEqual(stats.games_count, 2)
        self.assertEqual([e.appid for e in stats.entries], ["440", "620", "999"])
        # Профиль из loginusers.vdf: ник, логин и SteamID64 (а не только account_id)
        self.assertEqual(stats.persona_name, "Deck Master")
        self.assertEqual(stats.account_name, "deck")
        self.assertEqual(stats.steamid64, str(STEAMID64_BASE + 12345))
        self.assertEqual(stats.profile_name(), "Deck Master")

    def test_fetch_explicit_account_id(self) -> None:
        ssh = _FakeSSH(_make_sftp())
        stats = fetch_steam_stats(ssh, "999")
        self.assertEqual(stats.account_id, "999")
        self.assertEqual(stats.entries[0].appid, "440")
        self.assertEqual(stats.entries[1].playtime_minutes, 5)

    def test_fetch_falls_back_to_userdata(self) -> None:
        sftp = FakeSFTP()
        sftp.add_dir(f"{USERDATA}/777")
        sftp.add_dir(f"{USERDATA}/777/config")
        sftp.add_file(f"{USERDATA}/777/config/localconfig.vdf", LOCALCONFIG_VDF.encode("utf-8"))
        stats = fetch_steam_stats(_FakeSSH(sftp))
        self.assertEqual(stats.account_id, "777")
        self.assertEqual(stats.total_minutes, 10620)

    def test_fetch_missing_file_and_invalid_uid(self) -> None:
        sftp = FakeSFTP()
        sftp.add_file(f"{STEAM_DIR}/config/loginusers.vdf", LOGINUSERS_ACTIVE_12345.encode("utf-8"))
        ssh = _FakeSSH(sftp)
        stats = fetch_steam_stats(ssh)
        self.assertEqual(stats.account_id, "12345")
        self.assertEqual(stats.entries, [])
        self.assertEqual(stats.source_path, f"{USERDATA}/12345/config/localconfig.vdf")
        # Нецифровой явный uid игнорируется — используется активный профиль.
        self.assertEqual(fetch_steam_stats(ssh, "abc").account_id, "12345")

    def test_fetch_errors_return_empty(self) -> None:
        self.assertEqual(fetch_steam_stats(None).entries, [])

        class _BrokenSSH:
            def home_dir(self):
                return "/home/deck"

            def _get_sftp(self):
                raise OSError("no sftp")

        self.assertEqual(fetch_steam_stats(_BrokenSSH()).entries, [])
        empty = FakeSFTP()
        stats = fetch_steam_stats(_FakeSSH(empty))
        self.assertEqual(stats.account_id, "")
        self.assertEqual(stats.entries, [])


class SteamStatsDialogTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        try:
            from PySide6.QtWidgets import QApplication
        except Exception as exc:  # pragma: no cover
            raise unittest.SkipTest(f"PySide6 недоступен: {exc}")
        cls.app = QApplication.instance() or QApplication(["deckdeck-steam-stats-test"])

    def _host(self, connected: bool = True):
        calls = []

        def run_remote(name, fn, on_ok=None, on_err=None, auto_reconnect=True, use_lock=True):
            calls.append({"name": name, "fn": fn, "on_ok": on_ok, "on_err": on_err})

        def spawn(fn, name="worker"):
            fn()
            return None

        def ui_post(fn):
            fn()

        host = SimpleNamespace(
            connected=connected,
            run_remote=run_remote,
            set_status=mock.Mock(),
            msg_error=mock.Mock(),
            spawn=spawn,
            ui_post=ui_post,
            _calls=calls,
        )
        return host

    def _games(self):
        return [
            SteamGame("440", "Team Fortress 2", "Team Fortress 2", "/lib", "/lib/tf2", 1, 0, 0, "", False),
            SteamGame("620", "Portal 2", "Portal 2", "/lib", "/lib/portal2", 1, 0, 0, "", False),
        ]

    def test_dialog_renders_summary_and_top_games(self) -> None:
        from steamdeck_manager.gui.steam_stats_dialog import SteamStatsDialog

        host = self._host()
        dlg = SteamStatsDialog(None, host, games=self._games())
        self.addCleanup(dlg._shutdown)
        self.addCleanup(dlg.deleteLater)
        self.assertEqual(host._calls[0]["name"], "steam-stats")
        stats = summarize_playtime(parse_localconfig_playtime(LOCALCONFIG_VDF), account_id="12345")
        dlg._on_stats(dlg._seq, stats)
        self.assertEqual(dlg.total_value.text(), "177.0 ч")
        self.assertEqual(dlg.games_value.text(), "2")
        self.assertEqual(dlg.account_value.text(), "12345")
        self.assertEqual(len(dlg._game_rows), 2)  # 999 с Playtime=0 не показывается
        first = dlg._game_rows[0]
        self.assertEqual(first["appid"], "440")
        self.assertEqual(first["name"], "Team Fortress 2")
        self.assertEqual(first["hours_label"].text(), "166.7 ч")
        self.assertEqual(dlg._game_rows[1]["name"], "Portal 2")
        self.assertIn("Обновлено", dlg.status_label.text())
        self.assertTrue(dlg.placeholder.isHidden() or not dlg.placeholder.isVisible())

    def test_dialog_empty_and_error_states(self) -> None:
        from steamdeck_manager.gui.steam_stats_dialog import SteamStatsDialog

        host = self._host()
        dlg = SteamStatsDialog(None, host)
        self.addCleanup(dlg._shutdown)
        self.addCleanup(dlg.deleteLater)
        dlg._on_stats(dlg._seq, SteamStats(account_id="12345"))
        self.assertEqual(dlg.total_value.text(), "—")
        self.assertEqual(dlg.games_value.text(), "—")
        self.assertIn("Статистика не найдена", dlg.placeholder.text())
        self.assertEqual(dlg._game_rows, [])

        dlg._load_stats()
        dlg._on_stats_err(dlg._seq, "connection reset")
        self.assertIn("connection reset", dlg.placeholder.text())
        self.assertIn("Не удалось", dlg.status_label.text())

    def test_dialog_without_connection(self) -> None:
        from steamdeck_manager.gui.steam_stats_dialog import SteamStatsDialog

        host = self._host(connected=False)
        dlg = SteamStatsDialog(None, host)
        self.addCleanup(dlg._shutdown)
        self.addCleanup(dlg.deleteLater)
        self.assertEqual(host._calls, [])
        self.assertIn("Нет подключения", dlg.placeholder.text())
        self.assertEqual(dlg._game_rows, [])

    def test_dialog_shows_full_account_and_cloud_meta(self) -> None:
        import tempfile
        from steamdeck_manager.gui.steam_stats_dialog import SteamStatsDialog

        host = self._host()
        with tempfile.TemporaryDirectory() as td:
            dlg = SteamStatsDialog(
                None, host, games=self._games(), names_cache_path=os.path.join(td, "names.json")
            )
            self.addCleanup(dlg._shutdown)
            self.addCleanup(dlg.deleteLater)
            stats = summarize_playtime(
                parse_localconfig_playtime(LOCALCONFIG_VDF),
                account_id="12345",
                persona_name="Deck Master",
                account_name="deck",
                steamid64=str(STEAMID64_BASE + 12345),
            )
            dlg._on_stats(dlg._seq, stats)
            # В карточке профиля — ник персонажа, логин, SteamID64 и AccountID
            self.assertEqual(dlg.account_value.text(), "Deck Master")
            self.assertIn("@deck", dlg.account_login.text())
            self.assertIn("AccountID 12345", dlg.account_login.text())
            self.assertIn(f"SteamID64: {STEAMID64_BASE + 12345}", dlg.account_steamid.text())
            self.assertFalse(dlg.active_chip.isHidden())
            self.assertTrue(dlg.btn_copy_steamid.isEnabled())
            # В строке игры — название, AppID, дата запуска и облако
            first = dlg._game_rows[0]
            self.assertEqual(first["name"], "Team Fortress 2")
            meta = first["meta_label"].text()
            self.assertIn("AppID 440", meta)
            self.assertIn("Запуск:", meta)
            self.assertNotIn("Облако:", meta)  # у 440 нет CloudLastSyncTime в фикстуре
            portal = next(row for row in dlg._game_rows if row["appid"] == "620")
            self.assertIn("Облако:", portal["meta_label"].text())

    def test_dialog_resolves_names_from_cache_and_resolver(self) -> None:
        import tempfile
        from steamdeck_manager.core.steam_app_names import save_app_names_cache
        from steamdeck_manager.gui.steam_stats_dialog import SteamStatsDialog

        host = self._host()
        with tempfile.TemporaryDirectory() as td:
            cache_path = os.path.join(td, "names.json")
            save_app_names_cache({"620": "Portal 2 (кэш)"}, path=cache_path)
            calls: list[list[str]] = []

            def resolver(ids: list[str]) -> dict:
                calls.append(list(ids))
                return {aid: f"Store Game {aid}" for aid in ids}

            dlg = SteamStatsDialog(
                None,
                host,
                games=self._games(),
                names_resolver=resolver,
                names_cache_path=cache_path,
            )
            self.addCleanup(dlg._shutdown)
            self.addCleanup(dlg.deleteLater)
            stats = summarize_playtime(
                [
                    AppPlaytime(appid="440", playtime_minutes=600, last_played=1700000000),
                    AppPlaytime(appid="620", playtime_minutes=120, last_played=1700000100),
                    AppPlaytime(appid="777", playtime_minutes=60, last_played=1700000200),
                ],
                account_id="12345",
            )
            dlg._on_stats(dlg._seq, stats)
            names = {row["appid"]: row["name"] for row in dlg._game_rows}
            self.assertEqual(names["440"], "Team Fortress 2")       # из установленных игр
            self.assertEqual(names["620"], "Portal 2")              # установленные игры важнее кэша
            self.assertEqual(names["777"], "Store Game 777")        # догружено резолвером
            self.assertTrue(calls)
            # повторный рендер не запускает резолвер заново для тех же данных
            before = len(calls)
            dlg._resolve_missing_names()
            self.assertEqual(len(calls), before)

    def test_panel_standalone_embedded(self) -> None:
        from steamdeck_manager.gui.steam_stats_dialog import SteamStatsPanel

        host = self._host()
        stats = summarize_playtime(
            [AppPlaytime(appid="440", playtime_minutes=120, last_played=1700000000)],
            account_id="12345",
            persona_name="Nick",
        )
        panel = SteamStatsPanel(None, host, games=self._games())
        self.addCleanup(panel._shutdown)
        self.addCleanup(panel.deleteLater)
        panel._on_stats(panel._seq, stats)
        self.assertEqual(panel.account_value.text(), "Nick")
        self.assertEqual(panel._game_rows[0]["name"], "Team Fortress 2")
        panel.refresh()
        self.assertEqual(len(host._calls), 2)


if __name__ == "__main__":
    unittest.main()
