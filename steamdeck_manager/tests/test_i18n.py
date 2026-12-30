"""Unit-тесты локализации интерфейса DeckDeck (i18n, каталог en.json, перезапуск)."""

from __future__ import annotations

import json
import os
import re
import tempfile
import unittest

from steamdeck_manager import i18n
from steamdeck_manager.restart import build_restart_command

_CYR = re.compile("[\u0410-\u044f\u0401\u0451]")


class I18nTranslationTests(unittest.TestCase):
    def setUp(self) -> None:
        i18n.reload_catalog()
        i18n.set_language("ru")

    def tearDown(self) -> None:
        i18n.set_language("ru")

    def test_russian_is_default_and_source(self) -> None:
        self.assertEqual(i18n.current_language(), "ru")
        self.assertEqual(i18n.tr("Отмена"), "Отмена")
        self.assertEqual(i18n.tr(""), "")
        # Даже при включённом английском повторный перевод идемпотентен.
        i18n.set_language("en")
        self.assertEqual(i18n.tr("Cancel"), "Cancel")
        self.assertEqual(i18n.tr(""), "")

    def test_normalize_language(self) -> None:
        self.assertEqual(i18n.normalize_language("en"), "en")
        self.assertEqual(i18n.normalize_language("EN-us"), "en")
        self.assertEqual(i18n.normalize_language("en_US"), "en")
        self.assertEqual(i18n.normalize_language("ru-RU"), "ru")
        self.assertEqual(i18n.normalize_language(""), "ru")
        self.assertEqual(i18n.normalize_language(None), "ru")
        self.assertEqual(i18n.normalize_language("de"), "ru")
        self.assertEqual(i18n.set_language("en"), "en")
        self.assertEqual(i18n.current_language(), "en")
        self.assertEqual(i18n.set_language("xx"), "ru")

    def test_exact_translations(self) -> None:
        i18n.set_language("en")
        self.assertEqual(i18n.tr("Отмена"), "Cancel")
        self.assertEqual(i18n.tr("Подключение"), "Connection")
        self.assertEqual(i18n.tr("Обновить"), "Refresh")
        self.assertEqual(i18n.tr("Удалить"), "Delete")

    def test_patterns_and_numeric_guard(self) -> None:
        i18n.set_language("en")
        self.assertEqual(i18n.tr("5.4 МБ"), "5.4 MB")
        self.assertEqual(i18n.tr("45.0 Вт·ч"), "45.0 Wh")
        # Короткие шаблоны-единицы не срабатывают без цифр.
        self.assertEqual(i18n.tr("вместе с"), "вместе с")
        # Неизвестная строка остаётся как есть.
        self.assertEqual(i18n.tr("Неизвестная строка 123"), "Неизвестная строка 123")

    def test_recursive_captures_and_segments(self) -> None:
        i18n.set_language("en")
        self.assertEqual(
            i18n.tr("Новая папка в активной панели «Этот компьютер»"),
            'New folder in active panel "This PC"',
        )
        self.assertEqual(i18n.tr("15.4 Вт · разряжается"), "15.4 W · discharging")
        self.assertEqual(i18n.tr("13 игр · 275.7 GB"), "13 games · 275.7 GB")
        self.assertEqual(
            i18n.tr("78% · здоровье 76% · циклы: 812 · Discharging"),
            "78% · health 76% · cycles: 812 · Discharging",
        )
        self.assertEqual(
            i18n.tr("137.5 GB / 475.0 GB · свободно 337.5 GB · ФС exfat"),
            "137.5 GB / 475.0 GB · 337.5 GB free · FS exfat",
        )
        self.assertEqual(
            i18n.tr("Процессов: 32 процесса  ·  CPU: 210%  ·  обновлено 00:58:23"),
            "Processes: 32 processes  ·  CPU: 210%  ·  updated 00:58:23",
        )
        self.assertEqual(
            i18n.tr("Proton: по умолчанию: GE-Proton10-22"),
            "Proton: default: GE-Proton10-22",
        )

    def test_multiline_translation(self) -> None:
        i18n.set_language("en")
        self.assertEqual(i18n.tr("Отмена\nЗакрыть"), "Cancel\nClose")
        self.assertEqual(i18n.tr("Отмена\n\nЗакрыть"), "Cancel\n\nClose")
        self.assertEqual(
            i18n.tr("  Детали: 12 МБ\n  Рекомендация: 5 с"),
            "  Details: 12 MB\n  Recommendation: 5 s",
        )

    def test_debug_missing_collects_untranslated(self) -> None:
        old = os.environ.get("DECK_I18N_DEBUG")
        os.environ["DECK_I18N_DEBUG"] = "1"
        try:
            i18n.reload_catalog()
            i18n.set_language("en")
            i18n.clear_missing()
            i18n.tr("Совершенно неизвестная строка")
            self.assertIn("Совершенно неизвестная строка", i18n.missing_texts())
            i18n.clear_missing()
            self.assertEqual(i18n.missing_texts(), [])
        finally:
            if old is None:
                os.environ.pop("DECK_I18N_DEBUG", None)
            else:
                os.environ["DECK_I18N_DEBUG"] = old


class I18nSettingsTests(unittest.TestCase):
    def tearDown(self) -> None:
        i18n.set_language("ru")

    def test_init_language_reads_settings(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "settings.json")
            with open(path, "w", encoding="utf-8") as fh:
                json.dump({"language": "en", "other": 1}, fh)
            self.assertEqual(i18n.init_language(path), "en")
            self.assertEqual(i18n.current_language(), "en")

    def test_init_language_fallback_on_bad_or_missing_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            missing = os.path.join(tmp, "missing.json")
            self.assertEqual(i18n.init_language(missing), "ru")
            bad = os.path.join(tmp, "bad.json")
            with open(bad, "w", encoding="utf-8") as fh:
                fh.write("{not json")
            self.assertEqual(i18n.init_language(bad), "ru")
            i18n.set_language("en")
            self.assertEqual(i18n.init_language(missing), "ru")

    def test_default_settings_path_uses_appdata(self) -> None:
        old = os.environ.get("APPDATA")
        os.environ["APPDATA"] = r"C:\Users\tester\AppData\Roaming"
        try:
            self.assertEqual(
                i18n.default_settings_path(),
                os.path.join(r"C:\Users\tester\AppData\Roaming", "SteamDeckManager", "settings.json"),
            )
        finally:
            if old is None:
                os.environ.pop("APPDATA", None)
            else:
                os.environ["APPDATA"] = old


class I18nCatalogTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.path = i18n.catalog_path()
        cls.data = json.loads(cls.path.read_text(encoding="utf-8"))

    def test_catalog_file_exists_and_nonempty(self) -> None:
        self.assertTrue(self.path.is_file())
        self.assertEqual(self.path.name, "en.json")
        self.assertGreater(len(self.data["exact"]), 1500)
        self.assertGreater(len(self.data["patterns"]), 900)

    def test_catalog_entries_valid(self) -> None:
        exact = self.data["exact"]
        patterns = self.data["patterns"]
        for ru, en in exact.items():
            self.assertIsInstance(ru, str)
            self.assertIsInstance(en, str)
            self.assertTrue(en.strip(), f"empty translation for {ru!r}")
            self.assertRegex(ru, _CYR, f"exact key without Cyrillic: {ru!r}")
        placeholder = re.compile(r"\{\d+\}")
        for ru, en in patterns.items():
            self.assertTrue(en.strip(), f"empty template for {ru!r}")
            ru_ph = set(placeholder.findall(ru))
            en_ph = set(placeholder.findall(en))
            self.assertTrue(ru_ph, f"template without placeholders: {ru!r}")
            self.assertEqual(ru_ph, en_ph, f"placeholder mismatch for {ru!r}")
            if not _CYR.search(ru):
                # Шаблоны без кириллицы допустимы только как «декораторы»
                # (например, "uptime {0}"), переводящие подстановку рекурсивно.
                self.assertEqual(ru, en, f"non-Cyrillic template must be identity: {ru!r}")
            rx, order, _lit = i18n._compile_ru_template(ru)
            self.assertTrue(order)
            self.assertTrue(rx.pattern.startswith("^") and rx.pattern.endswith("$"))

    def test_catalog_loads_without_errors(self) -> None:
        i18n.reload_catalog()
        i18n._ensure_catalog()  # type: ignore[attr-defined]
        self.assertTrue(i18n._exact)  # type: ignore[attr-defined]
        self.assertTrue(i18n._patterns)  # type: ignore[attr-defined]


class RestartCommandTests(unittest.TestCase):
    def test_frozen_command(self) -> None:
        cmd, cwd = build_restart_command(
            argv=[r"C:\Apps\DeckDeck\SteamDeckManager.exe", "--flag"],
            frozen=True,
            executable=r"C:\Apps\DeckDeck\SteamDeckManager.exe",
            cwd=r"C:\Apps\DeckDeck",
        )
        self.assertEqual(cmd, [r"C:\Apps\DeckDeck\SteamDeckManager.exe", "--flag"])
        self.assertEqual(cwd, r"C:\Apps\DeckDeck")

    def test_source_run_py_command(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            script = os.path.join(tmp, "run.py")
            open(script, "w", encoding="utf-8").close()
            cmd, cwd = build_restart_command(
                argv=["run.py", "--x"],
                frozen=False,
                executable=r"C:\Python311\python.exe",
                cwd=tmp,
            )
        self.assertEqual(cmd, [r"C:\Python311\python.exe", os.path.normpath(script), "--x"])
        self.assertEqual(cwd, tmp)

    def test_source_module_command(self) -> None:
        cmd, cwd = build_restart_command(
            argv=[r"C:\proj\steamdeck_manager\__main__.py", "--x"],
            frozen=False,
            executable="python.exe",
            cwd=r"C:\proj",
        )
        self.assertEqual(cmd, ["python.exe", "-m", "steamdeck_manager", "--x"])
        self.assertEqual(cwd, r"C:\proj")
        cmd2, _ = build_restart_command(
            argv=["-m"], frozen=False, executable="python.exe", cwd=r"C:\proj"
        )
        self.assertEqual(cmd2, ["python.exe", "-m", "steamdeck_manager"])


if __name__ == "__main__":
    unittest.main()
