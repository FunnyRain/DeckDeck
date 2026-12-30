"""Unit-тесты чистой логики мастера первого запуска (без Qt и сети)."""

from __future__ import annotations

import unittest

from steamdeck_manager import wizard_utils as wu


class ValidateConnectionTests(unittest.TestCase):
    def test_valid_fields(self) -> None:
        self.assertEqual(wu.validate_connection_fields("steamdeck.local", "22", "deck"), (True, ""))
        self.assertEqual(wu.validate_connection_fields(" 192.168.1.50 ", 2222, "deck"), (True, ""))
        self.assertEqual(wu.validate_connection_fields("deck.local", "22", ""), (True, ""))
        self.assertEqual(wu.validate_connection_fields("deck.local", "22"), (True, ""))

    def test_host_errors(self) -> None:
        ok, err = wu.validate_connection_fields("", "22", "deck")
        self.assertFalse(ok)
        self.assertEqual(err, wu.ERR_HOST_EMPTY)
        ok, err = wu.validate_connection_fields("   ", "22", "deck")
        self.assertFalse(ok)
        self.assertEqual(err, wu.ERR_HOST_EMPTY)
        ok, err = wu.validate_connection_fields("steam deck", "22", "deck")
        self.assertFalse(ok)
        self.assertEqual(err, wu.ERR_HOST_SPACES)

    def test_port_errors(self) -> None:
        for bad in ("", "abc", "0", "-1", "65536", "70000", "22.5", None):
            with self.subTest(port=bad):
                ok, err = wu.validate_connection_fields("deck.local", bad, "deck")
                self.assertFalse(ok)
                self.assertEqual(err, wu.ERR_PORT)

    def test_username_errors(self) -> None:
        ok, err = wu.validate_connection_fields("deck.local", "22", "bad user")
        self.assertFalse(ok)
        self.assertEqual(err, wu.ERR_USER_SPACES)


class NormalizeConnectionTests(unittest.TestCase):
    def test_normalizes(self) -> None:
        data = wu.normalize_connection(
            "  deck.local ", " 2222 ", " deck ", "secret", save_password=1, connect_now="yes"
        )
        self.assertEqual(
            data,
            {
                "host": "deck.local",
                "port": 2222,
                "username": "deck",
                "password": "secret",
                "save_password": True,
                "connect_now": True,
            },
        )
        self.assertIsInstance(data["port"], int)

    def test_defaults(self) -> None:
        data = wu.normalize_connection("deck.local", 22)
        self.assertEqual(data["username"], "deck")
        self.assertEqual(data["password"], "")
        self.assertFalse(data["save_password"])
        self.assertFalse(data["connect_now"])

        data2 = wu.normalize_connection("deck.local", "22", username="  ")
        self.assertEqual(data2["username"], "deck")

    def test_invalid_raises_value_error(self) -> None:
        with self.assertRaises(ValueError) as ctx:
            wu.normalize_connection("", "22", "deck")
        self.assertEqual(str(ctx.exception), wu.ERR_HOST_EMPTY)
        with self.assertRaises(ValueError):
            wu.normalize_connection("deck.local", "99999", "deck")


class SummaryTests(unittest.TestCase):
    def test_summary_states(self) -> None:
        base = {"host": "192.168.1.50", "port": 22, "username": "deck", "password": "pw"}
        text = wu.format_connection_summary({**base, "save_password": True}, verified=True)
        self.assertEqual(
            text,
            "Хост: 192.168.1.50:22\n"
            "Пользователь: deck\n"
            "Пароль: сохраняется (DPAPI)\n"
            "Проверка подключения: выполнена",
        )
        text2 = wu.format_connection_summary({**base, "save_password": False}, verified=False)
        self.assertIn("Пароль: не сохраняется", text2)
        self.assertIn("Проверка подключения: не выполнялась", text2)
        text3 = wu.format_connection_summary({**base, "password": "", "save_password": True}, verified=False)
        self.assertIn("Пароль: не указан", text3)

    def test_summary_defaults(self) -> None:
        text = wu.format_connection_summary({}, verified=False)
        self.assertTrue(text.startswith("Хост: —:22\n"))
        self.assertIn("Пользователь: deck", text)


class ShortenErrorTests(unittest.TestCase):
    def test_shorten_error(self) -> None:
        self.assertEqual(wu.shorten_error(""), "")
        self.assertEqual(wu.shorten_error(None), "")
        self.assertEqual(wu.shorten_error("  всё   хорошо \n работает "), "всё хорошо работает")
        long = "ошибка " * 100
        short = wu.shorten_error(long, limit=40)
        self.assertLessEqual(len(short), 40)
        self.assertTrue(short.endswith("…"))
        self.assertEqual(wu.shorten_error("abcdefghijklmnopqrstuvwxyz", limit=20), "abcdefghijklmnopqrs…")
        # слишком маленький лимит поднимается до 16
        self.assertEqual(wu.shorten_error("a" * 30, limit=2), "a" * 15 + "…")
        # слова по возможности не режутся посередине
        self.assertEqual(
            wu.shorten_error("Could not connect: connection refused by the remote host", limit=40),
            "Could not connect: connection refused…",
        )


if __name__ == "__main__":
    unittest.main()
