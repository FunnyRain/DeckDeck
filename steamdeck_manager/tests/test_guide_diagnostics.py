"""Unit-тесты справочника (core.guide, GuideDialog) и диагностики (core.diagnostics_bundle, ReportProblemDialog)."""

from __future__ import annotations

import datetime
import json
import os
import tempfile
import unittest
import urllib.parse
import zipfile
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from steamdeck_manager import __version__
from steamdeck_manager.core import diagnostics_bundle as db
from steamdeck_manager.core import guide
from steamdeck_manager.core.guide import (
    CHECKLIST_KEY,
    GUIDE_SECTIONS,
    GuideItem,
    GuideSection,
    all_items,
    all_tags,
    get_checklist,
    get_section,
    list_sections,
    progress,
    reset_checklist,
    search_guide,
    set_checklist,
    set_checklist_item,
)
from steamdeck_manager.core.profiles import Profile, ProfileStore
from steamdeck_manager.core.settings import SettingsStore


class _MemStore:
    def __init__(self, data=None):
        self.data = dict(data or {})

    def get(self, key, default=None):
        return self.data.get(key, default)

    def set(self, key, value):
        self.data[str(key)] = value

    def all(self):
        return dict(self.data)


class _BrokenStore:
    def get(self, key, default=None):
        raise RuntimeError("boom")

    def set(self, key, value):
        raise RuntimeError("disk full")


# ===========================================================================
# Справочник: контент и поиск
# ===========================================================================


class GuideContentTests(unittest.TestCase):
    EXPECTED_TITLES = [
        "Первые шаги",
        "SSH и подключение",
        "Игры и Proton",
        "Ярлыки Non-Steam",
        "Обслуживание и батарея",
        "Эмуляторы",
        "Безопасность",
    ]

    def test_sections_structure_and_titles(self):
        sections = list_sections()
        self.assertEqual(sections, GUIDE_SECTIONS)
        self.assertEqual(len(sections), 7)
        self.assertEqual([s.title for s in sections], self.EXPECTED_TITLES)
        ids = [s.id for s in sections]
        self.assertEqual(len(ids), len(set(ids)))
        item_ids: list[str] = []
        for section in sections:
            self.assertIsInstance(section, GuideSection)
            self.assertGreater(len(section.body), 120, section.id)
            self.assertTrue(section.tags, section.id)
            self.assertTrue(all(isinstance(tag, str) and tag.strip() for tag in section.tags))
            self.assertGreaterEqual(len(section.items), 4, section.id)
            for item in section.items:
                self.assertIsInstance(item, GuideItem)
                self.assertTrue(item.id.startswith(section.id + "."), item.id)
                self.assertTrue(item.text.strip())
                item_ids.append(item.id)
        self.assertEqual(len(item_ids), len(set(item_ids)))
        self.assertEqual(len(all_items()), len(item_ids))
        self.assertTrue(all_tags())
        self.assertEqual(len(all_tags()), len({tag.casefold() for tag in all_tags()}))
        self.assertEqual(get_section("ssh").title, "SSH и подключение")
        self.assertIsNone(get_section("nope"))
        self.assertIsNone(get_section(None))

    def test_search_case_insensitive_title_body_tags(self):
        for query in ("SSH", "ssh", "SsH", "  ssh  "):
            self.assertIn("ssh", [s.id for s in search_guide(query)], query)
        self.assertEqual([s.id for s in search_guide("steamdeck.local")], ["ssh"])
        self.assertEqual([s.id for s in search_guide("ЭМУЛЯТОРЫ")], ["emulators"])
        self.assertIn("games_proton", [s.id for s in search_guide("прОТоН")])
        self.assertIn("games_proton", [s.id for s in search_guide("ge-proton")])
        # поиск по тегам и тексту, которого нет в заголовке
        self.assertEqual([s.id for s in search_guide("fstrim")], ["maintenance"])
        self.assertIn("non_steam", [s.id for s in search_guide("shortcuts.vdf")])
        self.assertEqual([s.id for s in search_guide("retroarch")], ["emulators"])
        # ё и е считаются одинаковыми
        self.assertEqual(search_guide("надёжнее"), search_guide("надежнее"))
        self.assertIn("ssh", [s.id for s in search_guide("надежнее")])
        self.assertEqual([s.id for s in search_guide("НИЧЕГОНЕСУЩЕСТВУЕТ")], [])
        self.assertEqual([s.id for s in search_guide("")], list(SECTION_TITLES_IDS))

    def test_search_requires_all_tokens(self):
        self.assertEqual([s.id for s in search_guide("proton decky")], ["security"])
        # «proton» и «ssh» встречаются вместе в разделе безопасности
        self.assertEqual([s.id for s in search_guide("proton ssh")], ["security"])
        # а «emudeck» и «ssh» не встречаются ни в одном разделе
        self.assertEqual(search_guide("emudeck ssh"), [])
        self.assertEqual([s.id for s in search_guide("  ssh   steamdeck.local  ")], ["ssh"])

    def test_search_category_filter(self):
        self.assertEqual([s.id for s in search_guide("", "emulators")], ["emulators"])
        self.assertEqual([s.id for s in search_guide("emudeck", "emulators")], ["emulators"])
        self.assertEqual(search_guide("proton", "first_steps"), [])
        self.assertEqual([s.id for s in search_guide("proton", "games_proton")], ["games_proton"])
        self.assertEqual(search_guide("", "unknown"), [])
        self.assertEqual(search_guide("proton", "unknown"), [])
        # категория по заголовку и без учёта регистра
        self.assertEqual([s.id for s in search_guide("", "Безопасность")], ["security"])
        self.assertEqual([s.id for s in search_guide("", "SECURITY")], ["security"])
        self.assertEqual(len(search_guide("", None)), 7)
        self.assertEqual(len(search_guide(None, "")), 7)


SECTION_TITLES_IDS = [s.id for s in GUIDE_SECTIONS]


class GuideChecklistTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.store = SettingsStore(os.path.join(self._tmp.name, "settings.json"))
        self.total = len(all_items())

    def test_defaults_all_false(self):
        state = get_checklist(self.store)
        self.assertEqual(len(state), self.total)
        self.assertTrue(all(value is False for value in state.values()))
        self.assertEqual(progress(self.store), (0, self.total))
        self.assertEqual(get_checklist(None), state)
        self.assertEqual(progress(None), (0, self.total))

    def test_set_item_persists_and_reloads(self):
        state = set_checklist_item(self.store, "ssh.enable", True)
        self.assertTrue(state["ssh.enable"])
        self.assertEqual(progress(self.store), (1, self.total))
        raw = self.store.get(CHECKLIST_KEY)
        self.assertIsInstance(raw, dict)
        self.assertTrue(raw["ssh.enable"])
        self.assertEqual(set(raw), {item.id for item in all_items()})
        # переживает пересоздание хранилища
        reopened = SettingsStore(self.store.path)
        self.assertTrue(get_checklist(reopened)["ssh.enable"])
        self.assertEqual(progress(reopened), (1, self.total))
        set_checklist_item(self.store, "first_steps.charge", True)
        self.assertEqual(progress(self.store), (2, self.total))
        state = set_checklist_item(self.store, "ssh.enable", False)
        self.assertFalse(state["ssh.enable"])
        self.assertEqual(progress(self.store), (1, self.total))

    def test_unknown_item_ignored(self):
        before = get_checklist(self.store)
        after = set_checklist_item(self.store, "does.not.exist", True)
        self.assertEqual(after, before)
        self.assertIsNone(self.store.get(CHECKLIST_KEY))
        self.assertEqual(progress(self.store), (0, self.total))

    def test_corrupt_or_partial_checklist_tolerated(self):
        self.store.set(CHECKLIST_KEY, "garbage")
        self.assertEqual(progress(self.store), (0, self.total))
        self.store.set(CHECKLIST_KEY, [1, 2, 3])
        self.assertEqual(progress(self.store), (0, self.total))
        self.store.set(
            CHECKLIST_KEY,
            {"ssh.enable": "yes", "first_steps.charge": 1, "ssh.password": "no", "unknown.id": True},
        )
        state = get_checklist(self.store)
        self.assertTrue(state["ssh.enable"])
        self.assertTrue(state["first_steps.charge"])
        self.assertFalse(state["ssh.password"])
        self.assertNotIn("unknown.id", state)
        self.assertEqual(progress(self.store), (2, self.total))

    def test_broken_store_does_not_raise(self):
        self.assertEqual(progress(_BrokenStore()), (0, self.total))
        state = set_checklist_item(_BrokenStore(), "ssh.enable", True)
        self.assertTrue(state["ssh.enable"])
        reset_checklist(_BrokenStore())

    def test_set_and_reset_all(self):
        state = set_checklist(self.store, {"ssh.enable": True, "security.ssh_key": True, "bad": True})
        self.assertEqual(progress(self.store), (2, self.total))
        self.assertTrue(state["ssh.enable"])
        self.assertTrue(state["security.ssh_key"])
        self.assertNotIn("bad", state)
        state = reset_checklist(self.store)
        self.assertTrue(all(value is False for value in state.values()))
        self.assertEqual(progress(self.store), (0, self.total))


# ===========================================================================
# Диагностика: чистые функции
# ===========================================================================


class RedactionTests(unittest.TestCase):
    def test_is_sensitive_key(self):
        sensitive = (
            "password", "sudo_password", "password_blob", "passwd", "pwd", "pass", "passphrase",
            "api_key", "apikey", "steamgriddb_api_key", "SGDB_API_KEY", "token", "access_token",
            "secret", "client_secret", "private_key", "authorization", "cookie", "credentials",
            "key", "key_filename", "ssh_key", "sgdb_key", "session_id",
        )
        for key in sensitive:
            self.assertTrue(db.is_sensitive_key(key), key)
        safe = (
            "language", "anonymous_stats", "ui_prefs", "auth_mode", "save_password", "use_key",
            "key_type", "guide_checklist", "discord_rpc_enabled", "show_animations", "bypass",
            "compass", "keyboard_layout", "monkey", "hotkey", "", None,
        )
        for key in safe:
            self.assertFalse(db.is_sensitive_key(key), key)

    def test_redact_assignments(self):
        text = (
            '{"password": "hunter2", "api_key": "sgdb-secret", "token": "tok-123", '
            '"password_blob": "BASE64BLOB", "language": "ru"}'
        )
        clean = db.redact_text(text)
        for secret in ("hunter2", "sgdb-secret", "tok-123", "BASE64BLOB"):
            self.assertNotIn(secret, clean)
        self.assertIn('"password": "***"', clean)
        self.assertIn('"api_key": "***"', clean)
        self.assertIn('"language": "ru"', clean)
        self.assertEqual(db.redact_text("password=hunter2 user=deck"), "password=*** user=deck")
        self.assertEqual(db.redact_text("Пароль: qwerty"), "Пароль: ***")
        self.assertEqual(db.redact_text("token=abc, next=1"), "token=***, next=1")
        self.assertEqual(db.redact_text("api_key: 'my secret'"), "api_key: '***'")
        self.assertEqual(db.redact_text("secret=abc\npassword=def"), "secret=***\npassword=***")
        self.assertEqual(db.redact_text("auth_mode=password"), "auth_mode=password")
        self.assertEqual(db.redact_text(""), "")
        self.assertEqual(db.redact_text(None), "")

    def test_redact_tokens_urls_and_pem(self):
        ghp = "ghp_ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"
        pat = "github_pat_11ABCDEFG_abcdefghijklmnopqrstuvwxyz"
        sk = "sk-proj-1234567890abcdefghij"
        jwt = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.abcdefghijklmnop"
        pem = "-----BEGIN RSA PRIVATE KEY-----\nMIIEowIBAAKCAQEA\n-----END RSA PRIVATE KEY-----"
        raw = (
            f"gh={ghp} pat={pat} key={sk} jwt={jwt} "
            "Authorization: Bearer abcdef1234567890 "
            "url=https://user:topsecret@example.com/path\n" + pem
        )
        clean = db.redact_text(raw)
        for secret in (ghp, pat, sk, jwt, "abcdef1234567890", "topsecret", "MIIEowIBAAKCAQEA"):
            self.assertNotIn(secret, clean)
        self.assertIn("https://***@example.com/path", clean)
        self.assertIn("[приватный ключ скрыт]", clean)
        self.assertEqual(db.redact_text("обычный текст без секретов"), "обычный текст без секретов")

    def test_sanitize_settings_nested(self):
        data = {
            "language": "ru",
            "steamgriddb_api_key": "sgdb-secret",
            "nested": {
                "token": "tok-123",
                "password_blob": "BASE64BLOB",
                "safe": "value",
                "list": ["ok", "password=abc"],
            },
            "save_password": True,
            "auth_mode": "key",
            "note": "Bearer secret-token-xyz",
        }
        clean = db.sanitize_settings(data)
        self.assertEqual(clean["language"], "ru")
        self.assertEqual(clean["steamgriddb_api_key"], "***")
        self.assertEqual(clean["nested"]["token"], "***")
        self.assertEqual(clean["nested"]["password_blob"], "***")
        self.assertEqual(clean["nested"]["safe"], "value")
        self.assertEqual(clean["nested"]["list"], ["ok", "password=***"])
        self.assertIs(clean["save_password"], True)
        self.assertEqual(clean["auth_mode"], "key")
        self.assertNotIn("secret-token-xyz", clean["note"])
        dumped = json.dumps(clean, ensure_ascii=False)
        for secret in ("sgdb-secret", "tok-123", "BASE64BLOB", "secret-token-xyz", "password=abc"):
            self.assertNotIn(secret, dumped)
        # исходные данные не изменены
        self.assertEqual(data["steamgriddb_api_key"], "sgdb-secret")
        # выбор ключей и мусор на входе
        only = db.sanitize_settings(data, keys=["language", "steamgriddb_api_key"])
        self.assertEqual(set(only), {"language", "steamgriddb_api_key"})
        self.assertEqual(only["steamgriddb_api_key"], "***")
        self.assertEqual(db.sanitize_settings(None), {})
        self.assertEqual(db.sanitize_settings([1, 2]), {})

    def test_collect_settings(self):
        store = _MemStore(
            {
                "language": "ru",
                "sgdb_api_key": "super-secret",
                "password": "hunter2",
                "ui_prefs": {"scale": 110, "api_key": "nested-secret"},
                "nested": {"password": "pw", "ok": 1},
            }
        )
        clean = db.collect_settings(store)
        dumped = json.dumps(clean, ensure_ascii=False)
        for secret in ("super-secret", "hunter2", "nested-secret", '"pw"'):
            self.assertNotIn(secret, dumped)
        self.assertEqual(clean["language"], "ru")
        self.assertEqual(clean["ui_prefs"]["scale"], 110)
        self.assertEqual(db.collect_settings(None), {})
        self.assertEqual(db.collect_settings(_BrokenStore()), {})
        self.assertEqual(db.collect_settings(store, keys=["language"]), {"language": "ru"})

    def test_collect_profiles_redacted(self):
        profile = Profile(
            name="Мой Deck",
            host="deck.local",
            port=2222,
            username="deck",
            auth_mode="key",
            key_filename="C:/keys/id_ed25519",
            save_password=True,
            password_blob="BASE64SECRETBLOB==",
            mac="AA:BB:CC:DD:EE:FF",
        )
        with tempfile.TemporaryDirectory() as tmp:
            pstore = ProfileStore(os.path.join(tmp, "profiles.json"))
            pstore.save([profile])
            out = db.collect_profiles(pstore)
            self.assertEqual(
                out,
                [{"name": "Мой Deck", "host": "deck.local", "user": "deck", "port": 2222}],
            )
            self.assertEqual(set(out[0]), {"name", "host", "user", "port"})
            dumped = json.dumps(out, ensure_ascii=False)
            for secret in ("BASE64SECRETBLOB", "id_ed25519", "AA:BB"):
                self.assertNotIn(secret, dumped)
            # список словарей / объектов, дубликаты и мусорные поля
            mixed = db.collect_profiles(
                [
                    {"name": "A", "host": "a.local", "username": "u", "password": "pw", "key_filename": "k"},
                    {"name": "A", "host": "a.local", "username": "u", "port": 22},
                    {"name": "B", "host": "b.local", "user": "u2", "port": "bad"},
                    "garbage",
                ]
            )
            self.assertEqual(len(mixed), 2)
            self.assertEqual(mixed[0], {"name": "A", "host": "a.local", "user": "u", "port": 22})
            self.assertEqual(mixed[1]["port"], 22)
            self.assertEqual(db.collect_profiles(None), [])
            self.assertEqual(db.collect_profiles([]), [])

    def test_collect_deck_status_only_known_fields(self):
        status = {
            "hostname": "deck",
            "ip": "192.168.1.50",
            "user": "deck",
            "battery_percent": 55,
            "battery_status": "Discharging",
            "session_mode": "gaming",
            "cpu_temp_c": 61.5,
            "password": "hunter2",
            "token": "tok",
            "unknown_secret": "topsecret",
            "mode": "token=abc",
        }
        clean = db.collect_deck_status(status)
        self.assertEqual(clean["hostname"], "deck")
        self.assertEqual(clean["battery_percent"], 55)
        self.assertEqual(clean["session_mode"], "gaming")
        self.assertEqual(clean["cpu_temp_c"], 61.5)
        self.assertEqual(clean["mode"], "token=***")
        for key in ("password", "token", "unknown_secret"):
            self.assertNotIn(key, clean)
        self.assertEqual(db.collect_deck_status(None), {})
        self.assertEqual(db.collect_deck_status("garbage"), {})

    def test_collect_app_info_and_usage(self):
        info = db.collect_app_info()
        self.assertEqual(info["app_version"], __version__)
        self.assertTrue(info["python"])
        self.assertTrue(info["system"])
        self.assertIn(info["language"], ("ru", "en"))
        usage = db.collect_usage(usage={"launches": 3, "total_seconds": 12.5, "token": "tok-secret"})
        self.assertEqual(usage["launches"], 3)
        self.assertEqual(usage["total_seconds"], 12.5)
        self.assertEqual(usage["token"], "***")

        class FakeUsage:
            def snapshot(self):
                return {"launches": 7, "pages": {"games": 2}, "password": "pw"}

        usage2 = db.collect_usage(usage_store=FakeUsage())
        self.assertEqual(usage2["launches"], 7)
        self.assertEqual(usage2["password"], "***")

        class BrokenUsage:
            def snapshot(self):
                raise RuntimeError("boom")

        self.assertEqual(db.collect_usage(usage_store=BrokenUsage()), {})


class ReportBundleTests(unittest.TestCase):
    NOW = datetime.datetime(2026, 12, 31, 12, 30, 45)

    def _store(self, tmp):
        store = SettingsStore(os.path.join(tmp, "settings.json"))
        store.set("language", "ru")
        store.set("steamgriddb_api_key", "sgdb-SUPERSECRET")
        store.set("nested", {"password": "hunter2", "public": 1})
        return store

    def _profiles(self):
        return [
            Profile(
                name="Deck",
                host="deck.local",
                username="deck",
                key_filename="C:/keys/private",
                password_blob="BLOBSUPERSECRET",
            )
        ]

    def test_build_report_data_and_render(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = db.build_report_data(
                "Не подключается Deck",
                "Пишет: password=supersecret3 и token=abcd1234. Помогите!",
                store=self._store(tmp),
                profiles=self._profiles(),
                deck_status={"hostname": "steamdeck", "battery_percent": 77, "session_mode": "gaming"},
                usage={"launches": 5, "total_seconds": 60.0},
                screenshot_path=None,
                now=self.NOW,
            )
            self.assertEqual(data["generated_at"], "2026-12-31 12:30:45")
            self.assertEqual(data["timestamp"], "20261231_123045")
            self.assertEqual(data["title"], "Не подключается Deck")
            self.assertEqual(data["settings"]["language"], "ru")
            self.assertEqual(data["settings"]["steamgriddb_api_key"], "***")
            self.assertEqual(data["screenshot"], "")

            text = db.render_report(data)
            self.assertIn("DeckDeck — отчёт о проблеме", text)
            self.assertIn("2026-12-31 12:30:45", text)
            self.assertIn("Не подключается Deck", text)
            self.assertIn(f"Версия DeckDeck: {__version__}", text)
            self.assertIn("--- Приложение и система ---", text)
            self.assertIn("--- Настройки (секреты скрыты) ---", text)
            self.assertIn("--- Профили подключения (без паролей и ключей) ---", text)
            self.assertIn("- Deck: deck@deck.local:22", text)
            self.assertIn("--- Локальная статистика использования ---", text)
            self.assertIn("launches: 5", text)
            self.assertIn("--- Steam Deck (статус на момент отчёта) ---", text)
            self.assertIn("battery_percent: 77", text)
            for secret in (
                "sgdb-SUPERSECRET", "hunter2", "BLOBSUPERSECRET", "C:/keys/private",
                "supersecret3", "abcd1234",
            ):
                self.assertNotIn(secret, text)

    def test_report_data_exclusion_flags(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = db.build_report_data(
                "Заголовок",
                "Описание",
                store=self._store(tmp),
                profiles=self._profiles(),
                deck_status={"hostname": "steamdeck"},
                usage={"launches": 1},
                include_system=False,
                include_settings=False,
                include_deck_status=False,
                include_profiles=False,
                include_usage=False,
                now=self.NOW,
            )
            for key in ("app", "system", "settings", "deck_status", "profiles", "usage"):
                self.assertIsNone(data[key], key)
            text = db.render_report(data)
            self.assertIn("--- Заголовок ---", text)
            self.assertNotIn("--- Приложение и система ---", text)
            self.assertNotIn("--- Настройки", text)
            self.assertNotIn("--- Профили", text)
            self.assertNotIn("--- Локальная статистика", text)
            self.assertNotIn("--- Steam Deck", text)
            self.assertNotIn("sgdb-SUPERSECRET", text)

    def test_empty_deck_status_renders_placeholder(self):
        text = db.build_report_text(
            "T", "D", store=_MemStore(), profiles=[], deck_status={}, usage={}, now=self.NOW
        )
        self.assertIn("Статус Deck не передан", text)
        self.assertIn("Профили не сохранены", text)
        self.assertIn("Скриншот: не приложен", text)

    def test_create_report_zip_with_screenshot_and_collision(self):
        with tempfile.TemporaryDirectory() as tmp:
            out_dir = os.path.join(tmp, "out")
            shot = os.path.join(tmp, "shot.png")
            with open(shot, "wb") as fh:
                fh.write(b"\x89PNG\r\n\x1a\nFAKEPNG")
            store = self._store(tmp)
            path = db.create_report(
                "Падает игра",
                "Вылетает при запуске. password=hunter2",
                store=store,
                profiles=self._profiles(),
                deck_status={"hostname": "steamdeck", "battery_percent": 66},
                usage={"launches": 2},
                screenshot_path=shot,
                out_dir=out_dir,
                now=self.NOW,
            )
            self.assertEqual(path, os.path.join(os.path.abspath(out_dir), "deckdeck_report_20261231_123045.zip"))
            self.assertTrue(os.path.isfile(path))
            with zipfile.ZipFile(path) as zf:
                names = sorted(zf.namelist())
                self.assertEqual(names, ["report.txt", "screenshot.png"])
                text = zf.read("report.txt").decode("utf-8")
                self.assertEqual(zf.read("screenshot.png"), b"\x89PNG\r\n\x1a\nFAKEPNG")
            self.assertIn("Падает игра", text)
            self.assertIn(f"Версия DeckDeck: {__version__}", text)
            self.assertIn("battery_percent: 66", text)
            self.assertIn("Скриншот: приложен к архиву (shot.png)", text)
            for secret in ("sgdb-SUPERSECRET", "hunter2", "BLOBSUPERSECRET"):
                self.assertNotIn(secret, text)
            # коллизия по времени → суффикс _2
            path2 = db.create_report("B", "C", store=store, profiles=[], out_dir=out_dir, now=self.NOW)
            self.assertEqual(os.path.basename(path2), "deckdeck_report_20261231_123045_2.zip")
            self.assertTrue(os.path.isfile(path2))
            with zipfile.ZipFile(path2) as zf:
                self.assertEqual(zf.namelist(), ["report.txt"])
            # несуществующий скриншот игнорируется
            path3 = db.create_report(
                "B", "C", store=store, profiles=[], out_dir=out_dir, now=self.NOW,
                screenshot_path=os.path.join(tmp, "missing.png"),
            )
            with zipfile.ZipFile(path3) as zf:
                self.assertEqual(zf.namelist(), ["report.txt"])

    def test_default_reports_dir_uses_temp(self):
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(db.tempfile, "gettempdir", return_value=tmp):
                self.assertEqual(db.reports_dir(), os.path.join(tmp, "DeckDeck"))
                path = db.create_report("T", "D", store=_MemStore(), profiles=[], now=self.NOW)
                self.assertEqual(os.path.dirname(path), os.path.join(tmp, "DeckDeck"))
                self.assertEqual(os.path.basename(path), "deckdeck_report_20261231_123045.zip")
                self.assertTrue(os.path.isfile(path))

    def test_build_issue_url_encoding_and_truncation(self):
        title = "Не работает SSH & Proton?"
        body = "Шаги:\n1. Подключиться к Deck\n2. Ошибка: «timeout» & #42\npassword=hunter2"
        url = db.build_issue_url(title, body)
        self.assertTrue(url.startswith("https://github.com/FunnyRain/DeckDeck/issues/new?"))
        parsed = urllib.parse.urlparse(url)
        query = urllib.parse.parse_qs(parsed.query)
        self.assertEqual(query["title"], [title])
        self.assertEqual(len(query["body"]), 1)
        self.assertIn("Шаги:\n1. Подключиться к Deck", query["body"][0])
        self.assertNotIn("hunter2", query["body"][0])
        self.assertIn("password=***", query["body"][0])
        self.assertNotIn("labels", query)
        # & и ? в теле не ломают разбор
        self.assertIn("timeout» & #42", query["body"][0])

        long_body = "строка отчёта\n" * 1000
        long_url = db.build_issue_url("T", long_body)
        long_query = urllib.parse.parse_qs(urllib.parse.urlparse(long_url).query)
        self.assertLessEqual(len(long_query["body"][0]), db.ISSUE_BODY_LIMIT)
        self.assertLessEqual(len(long_query["body"][0]), 4000)
        self.assertIn("обрезано", long_query["body"][0])
        # заголовок тоже ограничен
        long_title_url = db.build_issue_url("Очень длинный заголовок " * 50, "b")
        tq = urllib.parse.parse_qs(urllib.parse.urlparse(long_title_url).query)
        self.assertLessEqual(len(tq["title"][0]), db.ISSUE_TITLE_LIMIT)
        # пустой заголовок → запасной
        empty = urllib.parse.parse_qs(urllib.parse.urlparse(db.build_issue_url("", "b")).query)
        self.assertEqual(empty["title"], ["Проблема с DeckDeck"])
        # метки и свой repo_url
        with_labels = db.build_issue_url("t", "b", labels="bug", repo_url="https://github.com/o/r/")
        labeled = urllib.parse.parse_qs(urllib.parse.urlparse(with_labels).query)
        self.assertEqual(labeled["labels"], ["bug"])
        self.assertTrue(with_labels.startswith("https://github.com/o/r/issues/new?"))


# ===========================================================================
# GUI (offscreen)
# ===========================================================================


class _QtCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            from PySide6.QtWidgets import QApplication
        except Exception as exc:  # pragma: no cover
            raise unittest.SkipTest(f"PySide6 недоступен: {exc}")
        cls.app = QApplication.instance() or QApplication(["deckdeck-guide-diag-test"])


class GuideDialogTests(_QtCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.store = SettingsStore(os.path.join(self._tmp.name, "settings.json"))
        self.total = len(all_items())

    def _dialog(self, **kwargs):
        from steamdeck_manager.gui.guide_dialog import GuideDialog

        dlg = GuideDialog(None, **kwargs)
        self.addCleanup(dlg.deleteLater)
        return dlg

    def test_dialog_renders_all_sections_and_progress(self):
        dlg = self._dialog(settings=self.store)
        all_ids = [s.id for s in GUIDE_SECTIONS]
        self.assertEqual(dlg.visible_section_ids(), all_ids)
        self.assertIsNone(dlg.empty_label)
        self.assertEqual(len(dlg._checkboxes), self.total)
        self.assertEqual(dlg.progress_pair(), (0, self.total))
        self.assertEqual(dlg.progress_label.text(), f"Выполнено: 0 из {self.total}")
        self.assertEqual(dlg.progress_bar.maximum(), self.total)
        self.assertEqual(dlg.progress_bar.value(), 0)
        self.assertEqual(dlg.category_combo.itemText(0), "Все разделы")
        self.assertEqual(dlg.category_combo.count(), len(GUIDE_SECTIONS) + 1)

    def test_dialog_search_and_category_filter(self):
        dlg = self._dialog(settings=self.store)
        dlg.search_edit.setText("steamdeck.local")
        self.assertEqual(dlg.visible_section_ids(), ["ssh"])
        self.assertEqual(len(dlg._checkboxes), len(get_section("ssh").items))

        dlg.search_edit.setText("прОТоН")
        self.assertEqual(dlg.visible_section_ids(), ["games_proton"])
        dlg.search_edit.setText("PROTON")
        self.assertIn("games_proton", dlg.visible_section_ids())
        self.assertGreater(len(dlg.visible_section_ids()), 1)

        # категория + поиск без совпадений
        idx = dlg.category_combo.findData("emulators")
        self.assertGreater(idx, 0)
        dlg.category_combo.setCurrentIndex(idx)
        # в категории «Эмуляторы» запрос «PROTON» не находит совпадений
        self.assertEqual(dlg.visible_section_ids(), [])
        dlg.search_edit.setText("")
        self.assertEqual(dlg.visible_section_ids(), ["emulators"])
        dlg.search_edit.setText("proton ssh")
        self.assertEqual(dlg.visible_section_ids(), [])
        self.assertIsNotNone(dlg.empty_label)
        self.assertEqual(len(dlg._checkboxes), 0)

        dlg.search_edit.setText("")
        self.assertEqual(dlg.visible_section_ids(), ["emulators"])
        dlg.select_section("")
        self.assertEqual(len(dlg.visible_section_ids()), 7)
        self.assertIsNone(dlg.empty_label)
        dlg.set_search_text("ничегонесуществует")
        self.assertEqual(dlg.visible_section_ids(), [])
        self.assertIsNotNone(dlg.empty_label)

    def test_dialog_checkbox_updates_progress_and_persists(self):
        dlg = self._dialog(settings=self.store)
        seen: list[tuple[int, int]] = []
        dlg.progress_changed.connect(lambda done, total: seen.append((done, total)))

        checkbox = dlg._checkboxes["ssh.enable"]
        self.assertFalse(checkbox.isChecked())
        checkbox.setChecked(True)
        self.assertEqual(seen, [(1, self.total)])
        self.assertEqual(dlg.progress_pair(), (1, self.total))
        self.assertEqual(dlg.progress_label.text(), f"Выполнено: 1 из {self.total}")
        self.assertEqual(dlg.progress_bar.value(), 1)
        self.assertTrue(self.store.get(CHECKLIST_KEY)["ssh.enable"])

        # фильтр не сбрасывает отметки и прогресс
        dlg.select_section("security")
        self.assertEqual(dlg.progress_pair(), (1, self.total))
        self.assertEqual(dlg.progress_label.text(), f"Выполнено: 1 из {self.total}")

        # новый диалог видит сохранённую отметку
        dlg2 = self._dialog(settings=self.store)
        self.assertEqual(dlg2.progress_pair(), (1, self.total))
        self.assertTrue(dlg2._checkboxes["ssh.enable"].isChecked())
        dlg2._checkboxes["ssh.enable"].setChecked(False)
        self.assertEqual(dlg2.progress_pair(), (0, self.total))
        self.assertEqual(dlg2.progress_label.text(), f"Выполнено: 0 из {self.total}")
        self.assertFalse(get_checklist(self.store)["ssh.enable"])

    def test_dialog_initial_section_query_and_saved_state(self):
        set_checklist_item(self.store, "security.ssh_key", True)
        dlg = self._dialog(settings=self.store, section_id="security")
        self.assertEqual(dlg.visible_section_ids(), ["security"])
        self.assertTrue(dlg._checkboxes["security.ssh_key"].isChecked())
        self.assertEqual(dlg.progress_pair(), (1, self.total))
        self.assertEqual(dlg.progress_label.text(), f"Выполнено: 1 из {self.total}")
        dlg.deleteLater()

        dlg2 = self._dialog(settings=self.store, query="fstrim")
        self.assertEqual(dlg2.visible_section_ids(), ["maintenance"])
        self.assertEqual(dlg2.progress_pair(), (1, self.total))
        dlg2.deleteLater()

        dlg3 = self._dialog(settings=self.store, section_id="unknown", query="ssh")
        self.assertIn("ssh", dlg3.visible_section_ids())
        self.assertEqual(dlg3.progress_pair(), (1, self.total))


class ReportProblemDialogTests(_QtCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.out_dir = os.path.join(self._tmp.name, "reports")
        self.store = SettingsStore(os.path.join(self._tmp.name, "settings.json"))
        self.store.set("language", "ru")
        self.store.set("steamgriddb_api_key", "sgdb-SECRET-VALUE")
        self.deck_status = {"hostname": "steamdeck", "battery_percent": 77, "session_mode": "gaming"}
        self.profiles = [Profile(name="Deck", host="deck.local", username="deck", password_blob="BLOBSECRET")]

    def _dialog(self, **kwargs):
        from steamdeck_manager.gui.report_problem_dialog import ReportProblemDialog

        params = dict(
            settings=self.store,
            profiles=self.profiles,
            deck_status=self.deck_status,
            usage={"launches": 4},
            out_dir=self.out_dir,
        )
        params.update(kwargs)
        dlg = ReportProblemDialog(None, **params)
        self.addCleanup(dlg.deleteLater)
        return dlg

    def test_initial_state_and_deck_checkbox(self):
        dlg = self._dialog()
        self.assertTrue(dlg.chk_system.isChecked())
        self.assertTrue(dlg.chk_settings.isChecked())
        self.assertTrue(dlg.chk_deck.isChecked())
        self.assertTrue(dlg.chk_deck.isEnabled())
        self.assertFalse(dlg.btn_open_folder.isEnabled())
        self.assertIn("не создан", dlg.path_label.text())
        self.assertIsNone(dlg.last_report_path)
        self.assertEqual(
            dlg.include_flags(),
            {"include_system": True, "include_settings": True, "include_deck_status": True},
        )
        dlg.deleteLater()

        dlg2 = self._dialog(deck_status=None)
        self.assertFalse(dlg2.chk_deck.isChecked())
        self.assertFalse(dlg2.chk_deck.isEnabled())
        self.assertFalse(dlg2.include_flags()["include_deck_status"])

    def test_generate_archive_shows_path_and_respects_flags(self):
        dlg = self._dialog(deck_status={})
        dlg.title_edit.setText("Не подключается Deck")
        dlg.desc_edit.setPlainText("После обновления выдаёт ошибку.\npassword=hunter2")
        dlg.btn_generate.click()
        path = dlg.last_report_path
        self.assertIsNotNone(path)
        self.assertTrue(os.path.isfile(path))
        self.assertEqual(os.path.dirname(path), os.path.abspath(self.out_dir))
        self.assertEqual(os.path.basename(path)[: len(db.REPORT_PREFIX)], db.REPORT_PREFIX)
        self.assertEqual(dlg.path_label.text(), path)
        self.assertTrue(dlg.btn_open_folder.isEnabled())
        self.assertIn("Архив создан", dlg.status_label.text())
        with zipfile.ZipFile(path) as zf:
            text = zf.read("report.txt").decode("utf-8")
        self.assertIn("Не подключается Deck", text)
        self.assertIn(f"Версия DeckDeck: {__version__}", text)
        self.assertIn("launches: 4", text)
        self.assertIn("deck@deck.local:22", text)
        self.assertIn("--- Настройки (секреты скрыты) ---", text)
        for secret in ("sgdb-SECRET-VALUE", "hunter2", "BLOBSECRET"):
            self.assertNotIn(secret, text)
        self.assertNotIn("--- Steam Deck", text)  # статус не передан

        # снимаем галочки — соответствующие разделы не попадают в новый архив
        dlg.chk_system.setChecked(False)
        dlg.chk_settings.setChecked(False)
        dlg.btn_generate.click()
        path2 = dlg.last_report_path
        self.assertNotEqual(path, path2)
        with zipfile.ZipFile(path2) as zf:
            text2 = zf.read("report.txt").decode("utf-8")
        self.assertNotIn("--- Приложение и система ---", text2)
        self.assertNotIn("--- Настройки", text2)
        self.assertIn("--- Профили подключения", text2)
        self.assertIn("--- Описание ---", text2)

        dlg2 = self._dialog()
        dlg2.title_edit.setText("Со статусом")
        dlg2.btn_generate.click()
        with zipfile.ZipFile(dlg2.last_report_path) as zf:
            text3 = zf.read("report.txt").decode("utf-8")
        self.assertIn("--- Steam Deck (статус на момент отчёта) ---", text3)
        self.assertIn("battery_percent: 77", text3)

    def test_copy_report_to_clipboard(self):
        dlg = self._dialog()
        dlg.title_edit.setText("Заголовок отчёта")
        dlg.desc_edit.setPlainText("Описание проблемы")
        dlg.btn_copy.click()
        from PySide6.QtWidgets import QApplication

        clip = QApplication.clipboard().text()
        self.assertIn("DeckDeck — отчёт о проблеме", clip)
        self.assertIn("Заголовок отчёта", clip)
        self.assertIn("Описание проблемы", clip)
        self.assertIn(f"Версия DeckDeck: {__version__}", clip)
        self.assertNotIn("sgdb-SECRET-VALUE", clip)
        self.assertEqual(dlg.last_report_text, clip)
        self.assertIn("скопирован", dlg.status_label.text().lower())

    def test_open_github_issue_uses_prefilled_url(self):
        from steamdeck_manager.gui import report_problem_dialog as rpd

        dlg = self._dialog()
        dlg.title_edit.setText("SSH не работает")
        dlg.desc_edit.setPlainText("Пишет timeout. password=hunter2")
        with mock.patch.object(rpd.QDesktopServices, "openUrl", return_value=True) as opened:
            dlg.btn_github.click()
        opened.assert_called_once()
        url = opened.call_args[0][0]
        self.assertTrue(url.isValid())
        text = url.toString()
        self.assertTrue(text.startswith("https://github.com/FunnyRain/DeckDeck/issues/new?"))
        query = urllib.parse.parse_qs(urllib.parse.urlparse(text).query)
        self.assertEqual(query["title"], ["SSH не работает"])
        body = query["body"][0]
        self.assertIn("Пишет timeout", body)
        self.assertIn(f"Версия DeckDeck: {__version__}", body)
        self.assertNotIn("hunter2", body)
        self.assertNotIn("sgdb-SECRET-VALUE", body)
        self.assertTrue(dlg.last_issue_url.startswith("https://github.com/FunnyRain/DeckDeck/issues/new?"))
        last_query = urllib.parse.parse_qs(urllib.parse.urlparse(dlg.last_issue_url).query)
        self.assertEqual(last_query["title"], ["SSH не работает"])
        self.assertEqual(last_query["body"], [body])
        self.assertIn("GitHub", dlg.status_label.text())
        # пустой заголовок заменяется запасным
        dlg.title_edit.setText("")
        fallback = urllib.parse.parse_qs(urllib.parse.urlparse(dlg.issue_url()).query)
        self.assertEqual(fallback["title"], ["Проблема с DeckDeck"])
        self.assertIn("Пишет timeout", fallback["body"][0])

    def test_open_folder_and_generate_failure(self):
        from steamdeck_manager.gui import report_problem_dialog as rpd
        from PySide6.QtCore import QUrl

        dlg = self._dialog()
        with mock.patch.object(rpd.QDesktopServices, "openUrl", return_value=True) as opened:
            dlg.btn_open_folder.click()  # пока архив не создан — кнопка отключена
            opened.assert_not_called()
            dlg.btn_generate.click()
            dlg.btn_open_folder.click()
            opened.assert_called_once()
            url = opened.call_args[0][0]
            self.assertEqual(url, QUrl.fromLocalFile(os.path.abspath(self.out_dir)))
            self.assertIn("Открываю папку", dlg.status_label.text())

        dlg2 = self._dialog()
        with mock.patch.object(rpd, "create_report", side_effect=OSError("disk full")):
            dlg2.btn_generate.click()
        self.assertIsNone(dlg2.last_report_path)
        self.assertFalse(dlg2.btn_open_folder.isEnabled())
        self.assertIn("Не удалось создать архив", dlg2.status_label.text())
        self.assertIn("disk full", dlg2.status_label.text())


if __name__ == "__main__":
    unittest.main()
