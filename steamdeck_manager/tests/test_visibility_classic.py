"""Тесты локализации классического интерфейса DeckDeck (без создания Qt-окон).

Проверяют, что ключевые подписи классических страниц/диалогов (футер, страница
«Подключение», сканирование сети, редактор/хэши/галерея) имеют английские
переводы в каталоге ``assets/locales/en.json`` и что составные строки
переводятся по частям (иначе в EN оставался русский текст).
"""

from __future__ import annotations

import re
import unittest

from steamdeck_manager import i18n
from steamdeck_manager.gui.common import shorten_text

_CYR = re.compile("[\u0410-\u044f\u0401\u0451]")


class ClassicVisibilityI18nTests(unittest.TestCase):
    def setUp(self) -> None:
        i18n.reload_catalog()
        i18n.set_language("en")

    def tearDown(self) -> None:
        i18n.set_language("ru")
        i18n.reload_catalog()

    def _assert_en(self, ru: str) -> str:
        en = i18n.tr(ru)
        self.assertTrue(en.strip(), f"empty translation for {ru!r}")
        self.assertIsNone(_CYR.search(en), f"untranslated in EN: {ru!r} -> {en!r}")
        return en

    def test_footer_and_header_labels_translated(self) -> None:
        for ru in (
            "Статистика",
            "Веб-интерфейс",
            "GitHub",
            "Подключение",
            "Обслуживание",
            "Настройте доступ к Steam Deck по SSH: профили, поиск в сети и ключи",
        ):
            self._assert_en(ru)

    def test_connect_page_labels_translated(self) -> None:
        for ru in (
            "Подключение к Steam Deck",
            "Параметры SSH-соединения и профили",
            "Мастер настройки",
            "Найти Deck",
            "Сводка о подключённом Steam Deck",
            "Ожидание",
            "В сети",
            "Рабочий стол",
            "Игровой режим",
            "Батарея",
            "Диск",
            "свободно 214.6 ГБ",
            "из 467.0 ГБ · 46% свободно",
        ):
            self._assert_en(ru)

    def test_scan_host_subtitle_parts_translated(self) -> None:
        # Строка собирается из двух частей; раньше переводилась целиком и
        # оставалась на русском в EN. Теперь каждая часть переводится отдельно.
        first = i18n.tr("Открыт SSH-порт 22. Выберите адрес — он подставится в поле «Хост».")
        second = i18n.tr("  Ваш IP: 192.168.1.10.")
        combined = first + second
        self.assertIn("SSH port 22", first)
        self.assertIn("Your IP: 192.168.1.10", second)
        self.assertIsNone(_CYR.search(combined), combined)

    def test_dialogs_and_pages_labels_translated(self) -> None:
        for ru in (
            "Найденные устройства",
            "Выбрать",
            "Синхронизация файлов",
            "Редактирование",
            "Редактирование — GameUserSettings.ini",
            "Алгоритм:",
            "Вычислить",
            "Копировать",
            "Скопировано ✓",
            "Закрыть",
            "Галерея скриншотов",
            "Скачать выбранные",
            "Открыть в файлах",
            "Извлечь",
            "Файл не найден",
            "Локальный файл: /tmp/a.txt",
            "Не удалось вычислить хэш на Deck: timeout",
            "Найдено скриншотов: 8 · выберите для превью, Ctrl/Shift — несколько",
        ):
            self._assert_en(ru)

    def test_shorten_text_keeps_tail_with_ellipsis(self) -> None:
        # Пути сохранений в SavesDialog показывают конец пути с «…» в начале.
        long_path = "/home/deck/.local/share/Steam/steamapps/compatdata/1091500/pfx/drive_c/users/steamuser/Saved Games"
        short = shorten_text(long_path, 40)
        self.assertTrue(short.startswith("…"))
        self.assertEqual(len(short), 40)
        self.assertTrue(long_path.endswith(short[1:]))
        self.assertEqual(shorten_text("short", 40), "short")
        self.assertEqual(shorten_text("", 40), "")


if __name__ == "__main__":
    unittest.main()
