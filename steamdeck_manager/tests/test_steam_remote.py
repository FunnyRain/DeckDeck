"""Unit-тесты core.steam_remote: AppID, Steam Store API (mock urllib), установка/статус."""

from __future__ import annotations

import errno
import json
import unittest
import urllib.error
from unittest import mock

import paramiko

from steamdeck_manager.core import (
    CommandResult,
    DeckConnectionError,
    DeckSSH,
    InstallStatus,
    SteamStoreError,
    StoreItem,
    build_install_url,
    build_uninstall_url,
    get_install_status,
    parse_appid,
    parse_install_status,
    remote_install,
    remote_uninstall,
    store_search,
)
from steamdeck_manager.core import steam_remote as steam_remote_module
from steamdeck_manager.core.deck_ops import REMOTE_ENV_PREFIX
from steamdeck_manager.core.steam_remote import (
    IMAGE_URL_TEMPLATE,
    app_details,
    build_remote_steam_command,
    format_price_cents,
)
from steamdeck_manager.tests.fakes import RecordingSSH
from steamdeck_manager.tests.test_core import FakeSFTP, _connected_patch

MAIN_STEAMAPPS = "/home/deck/.local/share/Steam/steamapps"


# ---------------------------------------------------------------------------
# Mock HTTP
# ---------------------------------------------------------------------------

class _FakeHTTPResponse:
    def __init__(self, data: bytes, status: int = 200) -> None:
        self._data = data
        self.status = status

    def read(self) -> bytes:
        return self._data

    def __enter__(self) -> "_FakeHTTPResponse":
        return self

    def __exit__(self, *exc) -> bool:
        return False


class _HTTPMock:
    """Подменить urllib.request.urlopen в steam_remote на фиксированный ответ/ошибку."""

    def __init__(self, payload=None, error: Exception | None = None) -> None:
        self.payload = payload
        self.error = error
        self.requests: list[tuple[object, float | None]] = []
        self._patcher = None

    def __enter__(self) -> "_HTTPMock":
        def fake_urlopen(request, timeout=None):
            self.requests.append((request, timeout))
            if self.error is not None:
                raise self.error
            payload = self.payload
            if isinstance(payload, bytes):
                data = payload
            elif isinstance(payload, str):
                data = payload.encode("utf-8")
            else:
                data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            return _FakeHTTPResponse(data)

        self._patcher = mock.patch.object(
            steam_remote_module.urllib.request, "urlopen", side_effect=fake_urlopen
        )
        self._patcher.start()
        return self

    def __exit__(self, *exc) -> bool:
        if self._patcher is not None:
            self._patcher.stop()
        return False


# ---------------------------------------------------------------------------
# parse_appid / ссылки / форматирование цены
# ---------------------------------------------------------------------------

class TestParseAppId(unittest.TestCase):
    def test_valid_variants(self) -> None:
        cases = {
            "990080": "990080",
            " 620 ": "620",
            "https://store.steampowered.com/app/990080/Hogwarts_Legacy/": "990080",
            "http://store.steampowered.com/app/620": "620",
            "store.steampowered.com/app/620": "620",
            "https://store.steampowered.com/app/620/?snr=1_7_15": "620",
            "https://Store.SteamPowered.com/app/440/Team_Fortress_2/": "440",
            "steam://install/620": "620",
            "steam://run/620": "620",
            "steam://uninstall/620": "620",
            "STEAM://INSTALL/730": "730",
            "  https://store.steampowered.com/app/123/  ": "123",
        }
        for text, expected in cases.items():
            with self.subTest(text=text):
                self.assertEqual(parse_appid(text), expected)

    def test_garbage_returns_none(self) -> None:
        for bad in (
            "",
            "   ",
            "abc",
            "620abc",
            "62 0",
            "-620",
            "62.0",
            "https://example.com/app/620",
            "https://store.steampowered.com/sub/12345/",
            "steam://rungameid/620",
            "steam://store/620",
            "steam://install/620abc",
            "steam://install/",
            "https://store.steampowered.com/app/abc/",
            "https://store.steampowered.com/app/",
            "app/620",
            None,
            620,
            ["620"],
        ):
            with self.subTest(bad=bad):
                self.assertIsNone(parse_appid(bad))  # type: ignore[arg-type]


class TestUrlsAndPriceFormatting(unittest.TestCase):
    def test_build_urls(self) -> None:
        self.assertEqual(build_install_url("620"), "steam://install/620")
        self.assertEqual(build_uninstall_url("620"), "steam://uninstall/620")
        self.assertEqual(build_install_url(" 990080 "), "steam://install/990080")
        self.assertEqual(build_install_url(620), "steam://install/620")  # type: ignore[arg-type]
        for bad in ("", "  ", "abc", "62 0", "../620", "620;rm -rf /", None, True, -1):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    build_install_url(bad)  # type: ignore[arg-type]
                with self.assertRaises(ValueError):
                    build_uninstall_url(bad)  # type: ignore[arg-type]

    def test_format_price_cents(self) -> None:
        # USD — как в Steam Store (cc=us): "$59.99", "$5.99" (точка, 2 знака)
        self.assertEqual(format_price_cents(5999, "USD"), "$59.99")
        self.assertEqual(format_price_cents(599, "usd"), "$5.99")
        self.assertEqual(format_price_cents(50000, "USD"), "$500.00")
        self.assertEqual(format_price_cents(50, "USD"), "$0.50")
        self.assertEqual(format_price_cents(123456789, "USD"), "$1,234,567.89")
        # Не-USD валюты — как раньше (если API внезапно вернул не USD)
        self.assertEqual(format_price_cents(199900, "RUB"), "1 999 ₽")
        self.assertEqual(format_price_cents(199900, "rub"), "1 999 ₽")
        self.assertEqual(format_price_cents(999, "EUR"), "9,99 €")
        self.assertEqual(format_price_cents(1234, "GBP"), "12,34 GBP")
        self.assertEqual(format_price_cents(123456789, "RUB"), "1 234 567,89 ₽")
        self.assertEqual(format_price_cents(199950, "RUB"), "1 999,50 ₽")
        self.assertEqual(format_price_cents(100000, "RUB"), "1 000 ₽")
        self.assertEqual(format_price_cents(50, "RUB"), "0,50 ₽")
        self.assertEqual(format_price_cents(1000, ""), "10")
        self.assertIsNone(format_price_cents(None, "RUB"))
        self.assertIsNone(format_price_cents("abc", "RUB"))
        self.assertIsNone(format_price_cents(-100, "RUB"))
        self.assertIsNone(format_price_cents(True, "RUB"))
        self.assertIsNone(format_price_cents(float("nan"), "RUB"))


# ---------------------------------------------------------------------------
# store_search / app_details (mock urllib)
# ---------------------------------------------------------------------------

SEARCH_PAYLOAD = {
    "total": 15,
    "items": [
        {
            # Реальный ответ storesearch для cc=us: цены в USD (initial 59.99, final 5.99)
            "type": "app",
            "id": 990080,
            "name": "Hogwarts Legacy",
            "price": {"currency": "USD", "initial": 5999, "final": 599},
            "platforms": {"windows": True, "mac": False, "linux": False},
        },
        {
            "type": "app",
            "id": 570,
            "name": "Dota 2",
            "platforms": {"windows": True, "mac": True, "linux": True},
        },
        {
            "type": "app",
            "id": 12345,
            "name": "Free Game",
            "price": {"currency": "USD", "final": 0, "initial": 0},
            "platforms": {"windows": True},
        },
        {"type": "dlc", "id": "not-numeric", "name": "Bad"},
        {"type": "app", "name": "No id"},
        "garbage",
        {
            "type": "app",
            "id": "620",
            "name": "String Id Game",
            "price": {"currency": "USD", "final": 5999},
        },
        {
            "type": "app",
            "id": 777,
            "name": "Euro Game",
            "price": {"currency": "EUR", "final": 999},
        },
        {
            "type": "app",
            "id": 778,
            "name": "Pound Game",
            "price": {"currency": "GBP", "final": 1234},
        },
        {"type": "app", "id": 779, "name": "No Final", "price": {"currency": "USD"}},
        {
            "type": "app",
            "id": 780,
            "name": "Bad Final",
            "price": {"currency": "USD", "final": "abc"},
        },
        {
            "type": "app",
            "id": 781,
            "name": "Big USD",
            "price": {"currency": "USD", "final": 123456789},
        },
        {
            "type": "app",
            "id": 782,
            "name": "Fraction Rub",
            "price": {"currency": "RUB", "final": 199950},
        },
        {
            "type": "app",
            "id": 783,
            "name": "Zero-string",
            "price": {"currency": "USD", "final": "0"},
        },
        {"type": "app", "id": 784, "name": "Null Price", "price": None},
    ],
}


class TestStoreSearch(unittest.TestCase):
    def test_request_format_and_user_agent(self) -> None:
        with _HTTPMock(SEARCH_PAYLOAD) as http:
            results = store_search("hogwarts legacy")
        self.assertEqual(len(http.requests), 1)
        request, timeout = http.requests[0]
        self.assertEqual(timeout, 12.0)
        self.assertEqual(
            request.full_url,
            "https://store.steampowered.com/api/storesearch/"
            "?term=hogwarts+legacy&cc=us&l=english",
        )
        self.assertIn("cc=us", request.full_url)
        self.assertIn("l=english", request.full_url)
        self.assertNotIn("cc=ru", request.full_url)
        self.assertIn("DeckDeck", request.get_header("User-agent"))
        self.assertGreaterEqual(len(results), 12)

    def test_cyrillic_query_urlencoded(self) -> None:
        with _HTTPMock({"total": 0, "items": []}) as http:
            self.assertEqual(store_search("Ведьмак 3"), [])
        request, _ = http.requests[0]
        self.assertIn("term=%D0%92%D0%B5%D0%B4%D1%8C%D0%BC%D0%B0%D0%BA+3", request.full_url)
        self.assertTrue(request.full_url.endswith("&cc=us&l=english"))

    def test_parsing_prices_platforms_and_skipping(self) -> None:
        with _HTTPMock(SEARCH_PAYLOAD):
            results = store_search("games", limit=50)
        self.assertEqual(
            [item.appid for item in results],
            [
                "990080",
                "570",
                "12345",
                "620",
                "777",
                "778",
                "779",
                "780",
                "781",
                "782",
                "783",
                "784",
            ],
        )
        for item in results:
            self.assertIsInstance(item, StoreItem)
            self.assertEqual(
                item.image_url,
                IMAGE_URL_TEMPLATE.format(appid=item.appid),
            )
            self.assertTrue(
                item.image_url.startswith(
                    "https://shared.akamai.steamstatic.com/store_item_assets/steam/apps/"
                )
            )
            self.assertTrue(item.image_url.endswith("/header.jpg"))

        hogwarts = results[0]
        self.assertEqual(hogwarts.name, "Hogwarts Legacy")
        self.assertEqual(hogwarts.price, "$5.99")  # USD: final 599 → "$5.99"
        self.assertFalse(hogwarts.is_free)
        self.assertEqual(hogwarts.platforms, "Win")
        self.assertEqual(
            hogwarts.image_url,
            "https://shared.akamai.steamstatic.com/store_item_assets/steam/apps/990080/header.jpg",
        )

        dota = results[1]
        self.assertEqual(dota.name, "Dota 2")
        self.assertEqual(dota.price, "Бесплатно")  # price отсутствует
        self.assertTrue(dota.is_free)
        self.assertEqual(dota.platforms, "Win, Mac, Linux")

        free = results[2]
        self.assertEqual(free.price, "Бесплатно")  # final == 0
        self.assertTrue(free.is_free)

        by_id = {item.appid: item for item in results}
        self.assertEqual(by_id["620"].price, "$59.99")
        self.assertFalse(by_id["620"].is_free)
        self.assertEqual(by_id["620"].platforms, "")
        # Если API внезапно вернул не USD — символ по валюте, как раньше
        self.assertEqual(by_id["777"].price, "9,99 €")
        self.assertEqual(by_id["778"].price, "12,34 GBP")
        self.assertEqual(by_id["779"].price, "")   # цена неизвестна
        self.assertFalse(by_id["779"].is_free)
        self.assertEqual(by_id["780"].price, "")
        self.assertFalse(by_id["780"].is_free)
        self.assertEqual(by_id["781"].price, "$1,234,567.89")
        self.assertEqual(by_id["782"].price, "1 999,50 ₽")
        self.assertEqual(by_id["783"].price, "Бесплатно")  # final "0"
        self.assertTrue(by_id["783"].is_free)
        self.assertEqual(by_id["784"].price, "Бесплатно")  # price: null
        self.assertTrue(by_id["784"].is_free)

    def test_limit(self) -> None:
        with _HTTPMock(SEARCH_PAYLOAD):
            self.assertEqual(len(store_search("games", limit=3)), 3)
            self.assertEqual(len(store_search("games", limit=1)), 1)

        # limit <= 0 и пустой запрос — без сетевого запроса
        with _HTTPMock(SEARCH_PAYLOAD) as http:
            self.assertEqual(store_search("games", limit=0), [])
            self.assertEqual(store_search("games", limit=-5), [])
            self.assertEqual(store_search(""), [])
            self.assertEqual(store_search("   "), [])
        self.assertEqual(http.requests, [])

    def test_empty_result(self) -> None:
        with _HTTPMock({"total": 0, "items": []}):
            self.assertEqual(store_search("nonexistent game xyz"), [])

    def test_errors(self) -> None:
        with _HTTPMock(error=urllib.error.URLError("network down")):
            with self.assertRaises(SteamStoreError):
                store_search("portal")
        http_error = urllib.error.HTTPError(
            "https://store.steampowered.com/api/storesearch/", 503, "Service Unavailable", {}, None
        )
        with _HTTPMock(error=http_error):
            with self.assertRaises(SteamStoreError):
                store_search("portal")
        with _HTTPMock(error=TimeoutError("timed out")):
            with self.assertRaises(SteamStoreError):
                store_search("portal")
        with _HTTPMock(payload=b"<html>not json</html>"):
            with self.assertRaises(SteamStoreError):
                store_search("portal")
        with _HTTPMock(payload=[1, 2, 3]):
            with self.assertRaises(SteamStoreError):
                store_search("portal")
        with _HTTPMock(payload={"total": 0}):  # нет items
            with self.assertRaises(SteamStoreError):
                store_search("portal")
        with _HTTPMock(payload={"items": "oops"}):
            with self.assertRaises(SteamStoreError):
                store_search("portal")


class TestAppDetails(unittest.TestCase):
    def test_details_paid(self) -> None:
        # Реальный ответ appdetails с cc=us: Hogwarts Legacy (990080) → success=true, $5.99
        payload = {
            "990080": {
                "success": True,
                "data": {
                    "name": "Hogwarts Legacy",
                    "is_free": False,
                    "price_overview": {
                        "currency": "USD",
                        "initial": 5999,
                        "final": 599,
                        "final_formatted": "$5.99",
                    },
                    "header_image": "https://cdn.example/steam/apps/990080/header.jpg",
                    "platforms": {"windows": True, "mac": False, "linux": False},
                },
            }
        }
        with _HTTPMock(payload) as http:
            item = app_details("990080")
        self.assertEqual(
            item,
            StoreItem(
                appid="990080",
                name="Hogwarts Legacy",
                price="$5.99",
                is_free=False,
                image_url="https://cdn.example/steam/apps/990080/header.jpg",
                platforms="Win",
            ),
        )
        request, timeout = http.requests[0]
        self.assertEqual(
            request.full_url,
            "https://store.steampowered.com/api/appdetails?appids=990080&cc=us&l=english",
        )
        self.assertIn("cc=us", request.full_url)
        self.assertNotIn("cc=ru", request.full_url)
        self.assertEqual(timeout, 12.0)
        self.assertIn("DeckDeck", request.get_header("User-agent"))

    def test_free_game_header_fallback_and_platforms(self) -> None:
        payload = {
            "570": {
                "success": True,
                "data": {
                    "name": "Dota 2",
                    "is_free": True,
                    "platforms": {"windows": True, "mac": True, "linux": True},
                },
            }
        }
        with _HTTPMock(payload):
            item = app_details("570")
        self.assertEqual(item.price, "Бесплатно")
        self.assertTrue(item.is_free)
        self.assertEqual(item.image_url, IMAGE_URL_TEMPLATE.format(appid="570"))
        self.assertEqual(item.platforms, "Win, Mac, Linux")

    def test_expensive_without_formatted_and_no_price(self) -> None:
        payload = {
            "10": {
                "success": True,
                "data": {
                    "name": "No Overview Paid",
                    "is_free": False,
                },
            },
            "11": {
                "success": True,
                "data": {
                    "name": "Zero Final",
                    "is_free": False,
                    "price_overview": {"currency": "USD", "final": 0},
                    "platforms": {"linux": True},
                },
            },
            "12": {
                "success": True,
                "data": {
                    "name": "Cents Final",
                    "is_free": False,
                    "price_overview": {"currency": "USD", "final": 5999},
                },
            },
            "13": {"success": True, "data": {"is_free": True}},
            "14": {
                "success": True,
                "data": {
                    "name": "Zero With Formatted",
                    "is_free": False,
                    "price_overview": {
                        "currency": "USD",
                        "final": 0,
                        "final_formatted": "$0.00",
                    },
                },
            },
            "15": {
                "success": True,
                "data": {
                    "name": "Non-USD Unexpected",
                    "is_free": False,
                    "price_overview": {"currency": "EUR", "final": 999},
                },
            },
            "16": {
                "success": True,
                "data": {
                    "name": "Formatted USD",
                    "is_free": False,
                    "price_overview": {
                        "currency": "USD",
                        "final": 5999,
                        "final_formatted": "$59.99",
                    },
                },
            },
        }
        with _HTTPMock(payload):
            no_price = app_details("10")
            self.assertEqual(no_price.price, "")
            self.assertFalse(no_price.is_free)
            self.assertEqual(no_price.platforms, "")
            self.assertEqual(no_price.image_url, IMAGE_URL_TEMPLATE.format(appid="10"))

            zero = app_details("11")
            self.assertEqual(zero.price, "Бесплатно")
            self.assertTrue(zero.is_free)
            self.assertEqual(zero.platforms, "Linux")

            cents = app_details("12")
            self.assertEqual(cents.price, "$59.99")
            self.assertFalse(cents.is_free)

            no_name = app_details("13")
            self.assertEqual(no_name.name, "AppID 13")
            self.assertEqual(no_name.price, "Бесплатно")
            self.assertTrue(no_name.is_free)

            # final == 0 → «Бесплатно», даже если API прислал final_formatted
            zero_fmt = app_details("14")
            self.assertEqual(zero_fmt.price, "Бесплатно")
            self.assertTrue(zero_fmt.is_free)

            # Неожиданная валюта (не USD) — не ломаемся, символ по валюте
            eur = app_details("15")
            self.assertEqual(eur.price, "9,99 €")
            self.assertFalse(eur.is_free)

            formatted = app_details("16")
            self.assertEqual(formatted.price, "$59.99")
            self.assertFalse(formatted.is_free)

    def test_errors(self) -> None:
        for payload in (
            {"620": {"success": False}},
            {"999": {"success": True, "data": {"name": "Other"}}},
            {"620": {"success": True, "data": None}},
            {"620": {"success": True}},
            {},
        ):
            with self.subTest(payload=payload):
                with _HTTPMock(payload):
                    with self.assertRaises(SteamStoreError):
                        app_details("620")
        with _HTTPMock(error=urllib.error.URLError("no network")):
            with self.assertRaises(SteamStoreError):
                app_details("620")
        with _HTTPMock(payload=b"not json"):
            with self.assertRaises(SteamStoreError):
                app_details("620")
        # нецифровой appid — ValueError до сетевого запроса
        with _HTTPMock({}) as http:
            for bad in ("abc", "", "  ", "../620"):
                with self.assertRaises(ValueError):
                    app_details(bad)
        self.assertEqual(http.requests, [])


# ---------------------------------------------------------------------------
# remote_install / remote_uninstall
# ---------------------------------------------------------------------------

class TestRemoteInstallCommands(unittest.TestCase):
    def test_remote_install_command(self) -> None:
        ok = CommandResult("", "ok\n", "", 0)
        ssh = RecordingSSH([ok])
        result = remote_install(ssh, "620")  # type: ignore[arg-type]
        self.assertIs(result, ok)
        self.assertEqual(len(ssh.calls), 1)
        cmd = ssh.calls[0]
        self.assertTrue(cmd.startswith(REMOTE_ENV_PREFIX))
        self.assertIn("export DISPLAY=:0;", cmd)
        self.assertIn('nohup setsid /usr/bin/steam "steam://install/620"', cmd)
        self.assertIn(">/dev/null 2>&1 < /dev/null &", cmd)
        self.assertTrue(cmd.endswith("& echo ok"))
        self.assertEqual(ssh.commands[0][1], 10.0)
        self.assertEqual(cmd, build_remote_steam_command("steam://install/620"))

    def test_remote_uninstall_command(self) -> None:
        ssh = RecordingSSH()
        remote_uninstall(ssh, " 440 ")  # type: ignore[arg-type]
        self.assertIn('nohup setsid /usr/bin/steam "steam://uninstall/440"', ssh.calls[0])
        self.assertTrue(ssh.calls[0].startswith(REMOTE_ENV_PREFIX))
        self.assertIn("export DISPLAY=:0;", ssh.calls[0])

    def test_invalid_appid_no_exec(self) -> None:
        for func, bad in (
            (remote_install, "abc"),
            (remote_install, ""),
            (remote_install, "62 0"),
            (remote_install, None),
            (remote_uninstall, "steam://install/620"),
            (remote_uninstall, "-1"),
        ):
            ssh = RecordingSSH()
            with self.subTest(func=func.__name__, bad=bad):
                with self.assertRaises(ValueError):
                    func(ssh, bad)  # type: ignore[arg-type]
                self.assertEqual(ssh.commands, [])

    def test_failure_result_and_exception(self) -> None:
        failed = CommandResult("", "echo ok", "", 1)
        ssh = RecordingSSH([failed])
        result = remote_install(ssh, "620")  # type: ignore[arg-type]
        self.assertEqual(result.exit_code, 1)

        ssh = RecordingSSH([DeckConnectionError("обрыв")])
        with self.assertRaises(DeckConnectionError):
            remote_uninstall(ssh, "620")  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# parse_install_status (чистая функция)
# ---------------------------------------------------------------------------

def make_acf(
    *,
    name: str | None = "Portal 2",
    appid: str | None = "620",
    flags: str | None = "4",
    downloaded: str | None = "1000",
    total: str | None = "1000",
    size: str | None = "2000",
    buildid: str | None = "123456",
) -> str:
    fields = [
        ("appid", appid),
        ("name", name),
        ("StateFlags", flags),
        ("BytesDownloaded", downloaded),
        ("BytesToDownload", total),
        ("SizeOnDisk", size),
        ("buildid", buildid),
    ]
    lines = ['"AppState"', "{"]
    for key, value in fields:
        if value is not None:
            lines.append(f'\t"{key}"\t\t"{value}"')
    lines.append("}")
    return "\n".join(lines)


class TestParseInstallStatus(unittest.TestCase):
    def test_not_installed(self) -> None:
        status = parse_install_status("620", None, False)
        self.assertEqual(
            status,
            InstallStatus(
                appid="620",
                found=False,
                name="",
                state="not_installed",
                bytes_downloaded=0,
                bytes_total=0,
                percent=None,
                size_on_disk=0,
                buildid="",
                raw_state_flags=0,
            ),
        )

    def test_downloading_without_manifest(self) -> None:
        status = parse_install_status("620", None, True)
        self.assertFalse(status.found)
        self.assertEqual(status.name, "")
        self.assertEqual(status.state, "downloading")
        self.assertIsNone(status.percent)
        self.assertEqual(status.bytes_total, 0)
        self.assertEqual(status.bytes_downloaded, 0)

        sized = parse_install_status("620", None, True, downloading_size=123456)
        self.assertEqual(sized.state, "downloading")
        self.assertFalse(sized.found)
        self.assertIsNone(sized.percent)
        self.assertEqual(sized.bytes_downloaded, 123456)
        self.assertEqual(sized.bytes_total, 0)

    def test_garbage_acf_treated_as_missing_manifest(self) -> None:
        for acf in ("", "   ", "not a vdf at all", '"Other" { "a" "b" }'):
            with self.subTest(acf=acf):
                self.assertEqual(parse_install_status("620", acf, False).state, "not_installed")
                self.assertFalse(parse_install_status("620", acf, False).found)
                downloading = parse_install_status("620", acf, True)
                self.assertEqual(downloading.state, "downloading")
                self.assertFalse(downloading.found)
                self.assertIsNone(downloading.percent)

    def test_installed(self) -> None:
        status = parse_install_status("620", make_acf(), False)
        self.assertTrue(status.found)
        self.assertEqual(status.appid, "620")
        self.assertEqual(status.name, "Portal 2")
        self.assertEqual(status.state, "installed")
        self.assertEqual(status.percent, 100.0)
        self.assertEqual(status.bytes_downloaded, 1000)
        self.assertEqual(status.bytes_total, 1000)
        self.assertEqual(status.size_on_disk, 2000)
        self.assertEqual(status.buildid, "123456")
        self.assertEqual(status.raw_state_flags, 4)

    def test_installed_with_zero_total_and_no_downloading(self) -> None:
        # (StateFlags & 4) != 0, downloading нет, BytesToDownload == 0 → installed
        acf = make_acf(flags="4", downloaded="0", total="0")
        status = parse_install_status("620", acf, False)
        self.assertEqual(status.state, "installed")
        self.assertEqual(status.percent, 100.0)
        # Отсутствующие поля байтов тоже дают total == 0 → installed
        acf2 = make_acf(flags="4", downloaded=None, total=None, buildid=None)
        status2 = parse_install_status("620", acf2, False)
        self.assertEqual(status2.state, "installed")
        self.assertEqual(status2.buildid, "")
        self.assertEqual(status2.bytes_total, 0)

    def test_downloading_with_progress(self) -> None:
        acf = make_acf(flags="1026", downloaded="5000000", total="10000000", size="20000000")
        status = parse_install_status("620", acf, True)
        self.assertTrue(status.found)
        self.assertEqual(status.state, "downloading")
        self.assertEqual(status.percent, 50.0)
        self.assertEqual(status.bytes_downloaded, 5000000)
        self.assertEqual(status.bytes_total, 10000000)
        self.assertEqual(status.size_on_disk, 20000000)
        self.assertEqual(status.raw_state_flags, 1026)

        # Прогресс 25% и без downloading_present (downloaded < total)
        acf2 = make_acf(flags="1026", downloaded="250", total="1000")
        status2 = parse_install_status("620", acf2, False)
        self.assertEqual(status2.state, "downloading")
        self.assertEqual(status2.percent, 25.0)

        # Флаг 4, но байты не докачаны и downloading_present нет → downloading
        acf3 = make_acf(flags="4", downloaded="100", total="1000")
        status3 = parse_install_status("620", acf3, False)
        self.assertEqual(status3.state, "downloading")
        self.assertEqual(status3.percent, 10.0)

    def test_downloading_present_blocks_installed_even_with_flag4(self) -> None:
        status = parse_install_status("620", make_acf(flags="4", downloaded="1000", total="1000"), True)
        self.assertEqual(status.state, "downloading")
        self.assertEqual(status.percent, 100.0)  # clamp 0..100
        self.assertTrue(status.found)

    def test_percent_rounding_and_clamping(self) -> None:
        acf = make_acf(flags="1026", downloaded="1", total="3")
        self.assertEqual(parse_install_status("620", acf, False).percent, 33.33)

        acf = make_acf(flags="1026", downloaded="0", total="1000")
        self.assertEqual(parse_install_status("620", acf, True).percent, 0.0)

        # downloaded > total, но downloading_present → clamp 100.0
        acf = make_acf(flags="1026", downloaded="2000", total="1000")
        self.assertEqual(parse_install_status("620", acf, True).percent, 100.0)

        # downloading_present при total == 0 → percent None
        acf = make_acf(flags="1026", downloaded="0", total="0")
        status = parse_install_status("620", acf, True)
        self.assertEqual(status.state, "downloading")
        self.assertIsNone(status.percent)

        # downloaded < total, total > 0, downloaded > total? нет; отрицательные → 0
        acf = make_acf(flags="1026", downloaded="-50", total="1000")
        status = parse_install_status("620", acf, False)
        self.assertEqual(status.bytes_downloaded, 0)
        self.assertEqual(status.percent, 0.0)

    def test_starting(self) -> None:
        # Манифест только что создан Steam: нет флагов и нет данных о загрузке
        acf = make_acf(flags="0", downloaded="0", total="0", size="0")
        status = parse_install_status("620", acf, False)
        self.assertTrue(status.found)
        self.assertEqual(status.state, "starting")
        self.assertIsNone(status.percent)
        self.assertEqual(status.raw_state_flags, 0)
        self.assertEqual(status.name, "Portal 2")

        # Отсутствующие StateFlags/байты → то же самое (starting)
        acf2 = make_acf(flags=None, downloaded=None, total=None, size=None)
        status2 = parse_install_status("620", acf2, False)
        self.assertEqual(status2.state, "starting")
        self.assertIsNone(status2.percent)

    def test_updating(self) -> None:
        # Флаг 4 снят (1026), байты уже скачаны, downloading нет → updating
        acf = make_acf(flags="1026", downloaded="1000", total="1000")
        status = parse_install_status("620", acf, False)
        self.assertTrue(status.found)
        self.assertEqual(status.state, "updating")
        self.assertIsNone(status.percent)
        self.assertEqual(status.raw_state_flags, 1026)

        # Флаг обновления, но нет байтовой информации → updating (флаги не нулевые)
        acf2 = make_acf(flags="2", downloaded="0", total="0")
        status2 = parse_install_status("620", acf2, False)
        self.assertEqual(status2.state, "updating")
        self.assertIsNone(status2.percent)

        # downloaded > total при снятом флаге 4 и без downloading → updating
        acf3 = make_acf(flags="2", downloaded="2000", total="1000")
        self.assertEqual(parse_install_status("620", acf3, False).state, "updating")

    def test_broken_numbers(self) -> None:
        acf = make_acf(
            flags="oops", downloaded="abc", total="xyz", size="-5", buildid=None
        )
        status = parse_install_status("620", acf, False)
        self.assertTrue(status.found)
        self.assertEqual(status.name, "Portal 2")
        self.assertEqual(status.raw_state_flags, 0)
        self.assertEqual(status.bytes_downloaded, 0)
        self.assertEqual(status.bytes_total, 0)
        self.assertEqual(status.size_on_disk, 0)
        self.assertEqual(status.buildid, "")
        self.assertEqual(status.state, "starting")  # всё нулевое → манифест только создан
        self.assertIsNone(status.percent)

        # Флаг 4 с «битыми» байтами: total=0 → installed по формуле
        acf2 = make_acf(flags="4", downloaded="abc", total="xyz", size="1.5e3")
        status2 = parse_install_status("620", acf2, False)
        self.assertEqual(status2.state, "installed")
        self.assertEqual(status2.percent, 100.0)
        self.assertEqual(status2.size_on_disk, 1500)

        # Отрицательные значения обнуляются; нечисловой StateFlags → 0 → updating (total>0)
        acf3 = make_acf(flags="", downloaded="-100", total="1000", size="-1")
        status3 = parse_install_status("620", acf3, False)
        self.assertEqual(status3.raw_state_flags, 0)
        self.assertEqual(status3.size_on_disk, 0)
        self.assertEqual(status3.bytes_downloaded, 0)
        self.assertEqual(status3.state, "downloading")
        self.assertEqual(status3.percent, 0.0)


# ---------------------------------------------------------------------------
# get_install_status (fake SFTP)
# ---------------------------------------------------------------------------

class TestGetInstallStatus(unittest.TestCase):
    def setUp(self) -> None:
        self.ssh = DeckSSH("deck.local")
        self.fake = FakeSFTP()

    def _patches(self):
        return (
            mock.patch.object(self.ssh, "_get_sftp", return_value=self.fake),
            _connected_patch(),
        )

    def _add_manifest(self, library: str = "/home/deck/.local/share/Steam", **fields) -> str:
        path = f"{library}/steamapps/appmanifest_{fields.get('appid', '620') or '620'}.acf"
        if fields.get("appid") is None:
            fields["appid"] = "620"
        self.fake.add_file(path, make_acf(**fields).encode("utf-8"))
        return path

    def test_installed_from_main_library(self) -> None:
        self._add_manifest()
        p1, p2 = self._patches()
        with p1, p2:
            status = get_install_status(self.ssh, "620")
        self.assertEqual(status.appid, "620")
        self.assertTrue(status.found)
        self.assertEqual(status.name, "Portal 2")
        self.assertEqual(status.state, "installed")
        self.assertEqual(status.percent, 100.0)
        self.assertEqual(status.size_on_disk, 2000)
        self.assertEqual(status.buildid, "123456")
        self.assertEqual(status.raw_state_flags, 4)
        self.assertEqual(status.bytes_downloaded, 1000)
        self.assertEqual(status.bytes_total, 1000)

    def test_not_installed(self) -> None:
        p1, p2 = self._patches()
        with p1, p2:
            status = get_install_status(self.ssh, "620")
        self.assertFalse(status.found)
        self.assertEqual(status.state, "not_installed")
        self.assertEqual(status.name, "")

    def test_downloading_with_manifest_and_downloading_dir(self) -> None:
        self._add_manifest(flags="1026", downloaded="500", total="1000")
        self.fake.add_dir(f"{MAIN_STEAMAPPS}/downloading/620")
        p1, p2 = self._patches()
        with p1, p2:
            status = get_install_status(self.ssh, "620")
        self.assertTrue(status.found)
        self.assertEqual(status.state, "downloading")
        self.assertEqual(status.percent, 50.0)

    def test_downloading_dir_without_manifest(self) -> None:
        self.fake.add_dir(f"{MAIN_STEAMAPPS}/downloading/620")
        p1, p2 = self._patches()
        with p1, p2:
            status = get_install_status(self.ssh, "620")
        self.assertFalse(status.found)
        self.assertEqual(status.state, "downloading")
        self.assertIsNone(status.percent)

    def test_manifest_in_extra_library(self) -> None:
        vdf = (
            '"libraryfolders"\n{\n'
            '\t"0" { "path" "/home/deck/.local/share/Steam" }\n'
            '\t"1" { "path" "/run/media/deck/SD Card/SteamLibrary" }\n'
            "}\n"
        )
        self.fake.add_file(f"{MAIN_STEAMAPPS}/libraryfolders.vdf", vdf.encode("utf-8"))
        sd_library = "/run/media/deck/SD Card/SteamLibrary"
        self.fake.add_file(
            f"{sd_library}/steamapps/appmanifest_440.acf",
            make_acf(
                name="Team Fortress 2",
                appid="440",
                flags="4",
                downloaded="0",
                total="0",
                size="25000000000",
                buildid="777",
            ).encode("utf-8"),
        )
        p1, p2 = self._patches()
        with p1, p2:
            status = get_install_status(self.ssh, "440")
        self.assertTrue(status.found)
        self.assertEqual(status.name, "Team Fortress 2")
        self.assertEqual(status.state, "installed")
        self.assertEqual(status.size_on_disk, 25000000000)
        self.assertEqual(status.buildid, "777")

    def test_extra_library_downloading_dir(self) -> None:
        vdf = (
            '"libraryfolders" {\n'
            '\t"0" { "path" "/home/deck/.local/share/Steam" }\n'
            '\t"1" { "path" "/mnt/sd/SteamLibrary" }\n'
            "}\n"
        )
        self.fake.add_file(f"{MAIN_STEAMAPPS}/libraryfolders.vdf", vdf.encode("utf-8"))
        self.fake.add_file(
            "/mnt/sd/SteamLibrary/steamapps/appmanifest_440.acf",
            make_acf(name="Team Fortress 2", appid="440", flags="1026", downloaded="100", total="1000").encode("utf-8"),
        )
        self.fake.add_dir("/mnt/sd/SteamLibrary/steamapps/downloading/440")
        p1, p2 = self._patches()
        with p1, p2:
            status = get_install_status(self.ssh, "440")
        self.assertTrue(status.found)
        self.assertEqual(status.state, "downloading")
        self.assertEqual(status.percent, 10.0)

    def test_main_manifest_preferred_over_extra_library(self) -> None:
        vdf = (
            '"libraryfolders" {\n'
            '\t"0" { "path" "/home/deck/.local/share/Steam" }\n'
            '\t"1" { "path" "/mnt/sd/SteamLibrary" }\n'
            "}\n"
        )
        self.fake.add_file(f"{MAIN_STEAMAPPS}/libraryfolders.vdf", vdf.encode("utf-8"))
        # В основной библиотеке — идёт загрузка
        self._add_manifest(flags="1026", downloaded="100", total="1000")
        # В дополнительной — «установлено»
        self.fake.add_file(
            "/mnt/sd/SteamLibrary/steamapps/appmanifest_620.acf",
            make_acf(flags="4", downloaded="1000", total="1000").encode("utf-8"),
        )
        p1, p2 = self._patches()
        with p1, p2:
            status = get_install_status(self.ssh, "620")
        self.assertEqual(status.state, "downloading")
        self.assertEqual(status.percent, 10.0)

    def test_broken_libraryfolders_ignored(self) -> None:
        self.fake.add_file(f"{MAIN_STEAMAPPS}/libraryfolders.vdf", b"garbage {{{")
        p1, p2 = self._patches()
        with p1, p2:
            status = get_install_status(self.ssh, "620")
        self.assertEqual(status.state, "not_installed")

    def test_permission_error_on_read_is_not_fatal(self) -> None:
        self.fake.open = mock.Mock(side_effect=PermissionError(errno.EACCES, "Permission denied"))  # type: ignore[method-assign]
        p1, p2 = self._patches()
        with p1, p2:
            status = get_install_status(self.ssh, "620")
        self.assertFalse(status.found)
        self.assertEqual(status.state, "not_installed")

    def test_downloading_stat_error_is_ignored(self) -> None:
        self._add_manifest(flags="4", downloaded="1000", total="1000")
        original_stat = self.fake.stat

        def stat_with_downloading_error(path):
            if "downloading" in path:
                raise PermissionError(errno.EACCES, "Permission denied", path)
            return original_stat(path)

        self.fake.stat = stat_with_downloading_error  # type: ignore[method-assign]
        p1, p2 = self._patches()
        with p1, p2:
            status = get_install_status(self.ssh, "620")
        self.assertEqual(status.state, "installed")

    def test_connection_lost_during_read_raises(self) -> None:
        self.fake.open = mock.Mock(side_effect=paramiko.SSHException("Server connection dropped"))  # type: ignore[method-assign]
        p1, p2 = self._patches()
        with p1, p2:
            with self.assertRaises(DeckConnectionError):
                get_install_status(self.ssh, "620")

    def test_not_connected_raises_connection_error(self) -> None:
        with self.assertRaises(DeckConnectionError):
            get_install_status(self.ssh, "620")

    def test_invalid_appid_raises_without_sftp(self) -> None:
        p1, p2 = self._patches()
        with p1, p2:
            for bad in ("abc", "", "62 0", None):
                with self.subTest(bad=bad):
                    with self.assertRaises(ValueError):
                        get_install_status(self.ssh, bad)  # type: ignore[arg-type]


if __name__ == "__main__":
    unittest.main()
