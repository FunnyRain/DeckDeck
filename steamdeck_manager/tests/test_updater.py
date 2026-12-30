"""Unit-тесты автообновления DeckDeck (без сети и без Qt)."""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
import time
import unittest
from unittest import mock

from steamdeck_manager import updater
from steamdeck_manager.core.settings import SettingsStore

API_URL = "https://api.github.com/repos/FunnyRain/DeckDeck/releases/latest"
INSTALLER_URL = "https://github.com/FunnyRain/DeckDeck/releases/download/v4.5.0/DeckDeck-Setup-4.5.0.exe"
PORTABLE_URL = "https://github.com/FunnyRain/DeckDeck/releases/download/v4.5.0/SteamDeckManager.exe"
CHECKSUMS_URL = "https://github.com/FunnyRain/DeckDeck/releases/download/v4.5.0/SHA256SUMS.txt"
INSTALLER_NAME = "DeckDeck-Setup-4.5.0.exe"


class FakeResponse:
    """Мини-ответ urllib: read(size), headers, close()."""

    def __init__(self, data, headers=None, length=None):
        self._data = data if isinstance(data, bytes) else str(data).encode("utf-8")
        self._pos = 0
        self.headers = {"Content-Length": str(len(self._data))} if headers is None else headers
        if length is not None:
            self.length = length
        self.closed = False
        self.read_sizes: list[int] = []

    def read(self, size=-1):
        self.read_sizes.append(size)
        if size is None or size < 0:
            chunk = self._data[self._pos:]
            self._pos = len(self._data)
        else:
            chunk = self._data[self._pos:self._pos + size]
            self._pos += len(chunk)
        return chunk

    def close(self):
        self.closed = True


class BrokenResponse(FakeResponse):
    """Ответ, падающий при втором чтении (обрыв соединения)."""

    def __init__(self, first_chunk: bytes):
        super().__init__(first_chunk * 3, headers={"Content-Length": str(len(first_chunk) * 3)})
        self._calls = 0

    def read(self, size=-1):
        self._calls += 1
        if self._calls > 1:
            raise OSError("connection reset")
        self._pos = len(self._data)
        return self._data[:size] if size and size > 0 else self._data


class FakeOpener:
    """Подделка urllib.request.urlopen: маршруты URL → bytes/callable/исключение."""

    def __init__(self, routes=None, errors=None):
        self.routes = dict(routes or {})
        self.errors = dict(errors or {})
        self.requests: list[tuple[str, object, float]] = []

    def __call__(self, request, timeout=None):
        url = getattr(request, "full_url", str(request))
        self.requests.append((url, request, timeout))
        if url in self.errors:
            raise self.errors[url]
        if url not in self.routes:
            raise OSError(f"нет маршрута для {url}")
        route = self.routes[url]
        if callable(route):
            return route(request, timeout)
        if isinstance(route, FakeResponse):
            return route
        return FakeResponse(route)


def _release_json(**overrides):
    data = {
        "tag_name": "v4.5.0",
        "name": "DeckDeck 4.5.0",
        "body": "## Что нового\n- **Улучшено** обновление",
        "published_at": "2026-12-30T10:00:00Z",
        "html_url": "https://github.com/FunnyRain/DeckDeck/releases/tag/v4.5.0",
        "draft": False,
        "prerelease": False,
        "assets": [
            {"name": "DeckDeck-Setup-4.5.0.exe", "browser_download_url": INSTALLER_URL, "size": 12345},
            {"name": "SteamDeckManager.exe", "browser_download_url": PORTABLE_URL, "size": 54321},
            {"name": "SHA256SUMS.txt", "browser_download_url": CHECKSUMS_URL, "size": 100},
        ],
    }
    data.update(overrides)
    return json.dumps(data).encode("utf-8")


class VersionTests(unittest.TestCase):
    def test_parse_version_basic(self) -> None:
        self.assertEqual(updater.parse_version("v4.4.0"), (4, 4, 0))
        self.assertEqual(updater.parse_version("4.4.0"), (4, 4, 0))
        self.assertEqual(updater.parse_version("V4.10.2"), (4, 10, 2))
        self.assertEqual(updater.parse_version("  v4.4.0  "), (4, 4, 0))
        self.assertEqual(updater.parse_version("4"), (4,))
        self.assertEqual(updater.parse_version("4.4.0+build.7"), (4, 4, 0))

    def test_parse_version_garbage(self) -> None:
        self.assertEqual(updater.parse_version(""), ())
        self.assertEqual(updater.parse_version("abc"), ())
        self.assertEqual(updater.parse_version("release-4.4.0"), ())
        self.assertEqual(updater.parse_version(None), ())
        self.assertEqual(updater.parse_version("v"), ())

    def test_parse_version_prerelease_is_below_release(self) -> None:
        pre = updater.parse_version("4.4.0-beta.1")
        self.assertEqual(pre[:3], (4, 4, 0))
        self.assertGreater(len(pre), 3)
        self.assertFalse(updater.is_newer("4.4.0-beta.1", "4.4.0"))
        self.assertTrue(updater.is_newer("4.4.0", "4.4.0-beta.1"))
        self.assertTrue(updater.is_newer("4.4.0-beta.2", "4.4.0-beta.1"))
        self.assertTrue(updater.is_newer("4.4.0-rc.1", "4.4.0-beta.2"))
        self.assertTrue(updater.is_newer("4.5.0", "4.4.0-beta.1"))
        self.assertFalse(updater.is_newer("4.4.0", "4.5.0-beta.1"))
        self.assertFalse(updater.is_newer("4.4.0-beta.1", "4.4.0-beta.1"))

    def test_is_newer(self) -> None:
        self.assertTrue(updater.is_newer("4.4.0", "4.3.0"))
        self.assertTrue(updater.is_newer("4.10.0", "4.9.0"))
        self.assertTrue(updater.is_newer("v4.4.1", "4.4.0"))
        self.assertTrue(updater.is_newer("5.0", "4.9.9"))
        self.assertFalse(updater.is_newer("4.4.0", "v4.4.0"))
        self.assertFalse(updater.is_newer("4.4.0", "4.4.0"))
        self.assertFalse(updater.is_newer("4.3.0", "4.4.0"))
        self.assertFalse(updater.is_newer("4.9.0", "4.10.0"))
        self.assertFalse(updater.is_newer("4.4.0", "4.4"))
        self.assertFalse(updater.is_newer("4.4.0", "4.4.0.0"))
        self.assertFalse(updater.is_newer("garbage", "4.4.0"))
        self.assertFalse(updater.is_newer("4.5.0", "garbage"))
        self.assertFalse(updater.is_newer("garbage", "garbage"))
        self.assertFalse(updater.is_newer(None, "4.4.0"))
        self.assertFalse(updater.is_newer("4.5.0", None))


class CheckLatestReleaseTests(unittest.TestCase):
    def test_new_release_returns_release_info(self) -> None:
        opener = FakeOpener({API_URL: lambda req, timeout: FakeResponse(_release_json())})
        info = updater.check_latest_release("4.4.0", opener=opener)
        self.assertIsNotNone(info)
        assert info is not None
        self.assertIsInstance(info, updater.ReleaseInfo)
        self.assertEqual(info.version, "4.5.0")
        self.assertEqual(info.tag, "v4.5.0")
        self.assertEqual(info.name, "DeckDeck 4.5.0")
        self.assertIn("Улучшено", info.notes)
        self.assertEqual(info.published_at, "2026-12-30T10:00:00Z")
        self.assertEqual(info.html_url, "https://github.com/FunnyRain/DeckDeck/releases/tag/v4.5.0")
        self.assertEqual(info.installer_name, "DeckDeck-Setup-4.5.0.exe")
        self.assertEqual(info.installer_url, INSTALLER_URL)
        self.assertEqual(info.installer_size, 12345)
        self.assertEqual(info.portable_url, PORTABLE_URL)
        self.assertEqual(info.checksums_url, CHECKSUMS_URL)

        self.assertEqual(len(opener.requests), 1)
        url, req, timeout = opener.requests[0]
        self.assertEqual(url, API_URL)
        self.assertEqual(timeout, 6.0)
        self.assertEqual(req.get_header("User-agent"), "DeckDeck/4.4.0")
        self.assertEqual(req.get_header("Accept"), "application/vnd.github+json")

    def test_custom_repo_and_timeout(self) -> None:
        url = "https://api.github.com/repos/Other/Repo/releases/latest"
        opener = FakeOpener({url: lambda req, timeout: FakeResponse(_release_json())})
        info = updater.check_latest_release("4.4.0", repo="Other/Repo", timeout=2.5, opener=opener)
        self.assertIsNotNone(info)
        self.assertEqual(opener.requests[0][0], url)
        self.assertEqual(opener.requests[0][2], 2.5)

    def test_same_or_older_release_returns_none(self) -> None:
        for tag in ("v4.4.0", "4.4.0", "v4.3.9", "v4.4.0-beta.1"):
            with self.subTest(tag=tag):
                opener = FakeOpener({API_URL: lambda req, timeout, t=tag: FakeResponse(_release_json(tag_name=t))})
                self.assertIsNone(updater.check_latest_release("4.4.0", opener=opener))

    def test_draft_and_prerelease_ignored(self) -> None:
        for flags in ({"draft": True}, {"prerelease": True}):
            with self.subTest(flags=flags):
                opener = FakeOpener({API_URL: lambda req, timeout, f=flags: FakeResponse(_release_json(**f))})
                self.assertIsNone(updater.check_latest_release("4.4.0", opener=opener))

    def test_errors_return_none(self) -> None:
        cases = [
            FakeOpener(errors={API_URL: OSError("offline")}),
            FakeOpener(errors={API_URL: TimeoutError("timeout")}),
            FakeOpener({API_URL: lambda req, timeout: FakeResponse(b"{not json")}),
            FakeOpener({API_URL: lambda req, timeout: FakeResponse(b"[]")}),
            FakeOpener({}),  # нет маршрута
        ]
        for opener in cases:
            with self.subTest(opener=opener):
                self.assertIsNone(updater.check_latest_release("4.4.0", opener=opener))

    def test_raise_errors_for_manual_check(self) -> None:
        """Ручная проверка отличает «нет связи» (исключение) от «нет обновлений» (None)."""
        for opener in (
            FakeOpener(errors={API_URL: OSError("offline")}),
            FakeOpener({API_URL: lambda req, timeout: FakeResponse(b"{not json")}),
            FakeOpener({}),  # нет маршрута
        ):
            with self.subTest(opener=opener):
                with self.assertRaises(Exception):
                    updater.check_latest_release("4.4.0", opener=opener, raise_errors=True)
        # Нет тега (например, ответ с ошибкой API) — тоже ошибка при raise_errors.
        no_tag = FakeOpener({API_URL: lambda req, timeout: FakeResponse(b'{"message":"rate limit"}')})
        with self.assertRaises(ValueError):
            updater.check_latest_release("4.4.0", opener=no_tag, raise_errors=True)
        # Актуальная версия / пререлиз — не ошибка, а честный None.
        same = FakeOpener({API_URL: lambda req, timeout: FakeResponse(_release_json(tag_name="v4.4.0"))})
        self.assertIsNone(updater.check_latest_release("4.4.0", opener=same, raise_errors=True))

    def test_installer_fallback_and_optional_assets(self) -> None:
        data = json.loads(_release_json().decode("utf-8"))
        data["assets"] = [
            {"name": "readme.txt", "browser_download_url": "https://x/readme.txt", "size": 10},
            {"name": "Setup-DeckDeck.exe", "browser_download_url": "https://x/Setup-DeckDeck.exe", "size": 77},
            {"name": "other.exe", "browser_download_url": "https://x/other.exe", "size": 5},
        ]
        opener = FakeOpener({API_URL: lambda req, timeout: FakeResponse(json.dumps(data).encode("utf-8"))})
        info = updater.check_latest_release("4.4.0", opener=opener)
        self.assertIsNotNone(info)
        assert info is not None
        self.assertEqual(info.installer_name, "Setup-DeckDeck.exe")
        self.assertEqual(info.installer_url, "https://x/Setup-DeckDeck.exe")
        self.assertEqual(info.installer_size, 77)
        self.assertIsNone(info.portable_url)
        self.assertIsNone(info.checksums_url)

    def test_no_assets_gives_none_installer(self) -> None:
        data = json.loads(_release_json().decode("utf-8"))
        data["assets"] = []
        opener = FakeOpener({API_URL: lambda req, timeout: FakeResponse(json.dumps(data).encode("utf-8"))})
        info = updater.check_latest_release("4.4.0", opener=opener)
        self.assertIsNotNone(info)
        assert info is not None
        self.assertIsNone(info.installer_name)
        self.assertIsNone(info.installer_url)
        self.assertIsNone(info.portable_url)
        self.assertIsNone(info.checksums_url)


class ChecksumsTests(unittest.TestCase):
    def test_fetch_checksums_parses_lines(self) -> None:
        h1, h2, h3 = "a" * 64, "b" * 64, "0123456789abcdef" * 4
        text = (
            f"{h1}  DeckDeck-Setup-4.5.0.exe\r\n"
            f"{h2} *SteamDeckManager.exe\n"
            f"{h3}  ./sub/file.bin\n"
            "мусор\n"
            f"{'c' * 63}  short.txt\n"
            f"{'d' * 64}  \n"
        )
        opener = FakeOpener({CHECKSUMS_URL: lambda req, timeout: FakeResponse(text)})
        result = updater.fetch_checksums(CHECKSUMS_URL, opener=opener)
        self.assertEqual(
            result,
            {
                "DeckDeck-Setup-4.5.0.exe": h1,
                "SteamDeckManager.exe": h2,
                "sub/file.bin": h3,
            },
        )
        self.assertEqual(opener.requests[0][0], CHECKSUMS_URL)

    def test_fetch_checksums_errors_return_empty(self) -> None:
        self.assertEqual(updater.fetch_checksums(None), {})
        self.assertEqual(updater.fetch_checksums(""), {})
        opener = FakeOpener(errors={CHECKSUMS_URL: OSError("offline")})
        self.assertEqual(updater.fetch_checksums(CHECKSUMS_URL, opener=opener), {})
        empty = FakeOpener({CHECKSUMS_URL: lambda req, timeout: FakeResponse(b"")})
        self.assertEqual(updater.fetch_checksums(CHECKSUMS_URL, opener=empty), {})


class DownloadUpdateTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = self._tmp.name
        self.data = bytes(range(256)) * 700  # 179 200 байт > 2 чанков по 64 КБ
        self.sha = hashlib.sha256(self.data).hexdigest()

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _release(self, checksums_url=CHECKSUMS_URL, installer_url=INSTALLER_URL, installer_name=INSTALLER_NAME):
        return updater.ReleaseInfo(
            version="4.5.0",
            tag="v4.5.0",
            name="DeckDeck 4.5.0",
            notes="",
            published_at="2026-12-30T10:00:00Z",
            html_url="https://github.com/FunnyRain/DeckDeck/releases/tag/v4.5.0",
            installer_name=installer_name,
            installer_url=installer_url,
            installer_size=len(self.data),
            portable_url=PORTABLE_URL,
            checksums_url=checksums_url,
        )

    def _opener(self, checksums_text: str, respect_length: bool = True):
        responses = []

        def installer_route(req, timeout):
            resp = FakeResponse(self.data, headers={"Content-Length": str(len(self.data))})
            responses.append(resp)
            return resp

        routes = {
            INSTALLER_URL: installer_route,
            CHECKSUMS_URL: lambda req, timeout: FakeResponse(checksums_text.encode("utf-8")),
        }
        return FakeOpener(routes), responses

    def test_download_ok_with_checksum_and_progress(self) -> None:
        opener, responses = self._opener(f"{self.sha}  {INSTALLER_NAME}\n")
        dest = os.path.join(self.tmp, "updates")
        calls: list[tuple[int, int]] = []
        path = updater.download_update(
            self._release(), dest_dir=dest, progress=lambda d, t: calls.append((d, t)), opener=opener
        )
        self.assertEqual(path, os.path.join(dest, INSTALLER_NAME))
        assert path is not None
        with open(path, "rb") as fh:
            self.assertEqual(fh.read(), self.data)
        self.assertFalse(os.path.exists(path + ".part"))
        self.assertEqual(calls[0], (0, len(self.data)))
        self.assertEqual(calls[-1], (len(self.data), len(self.data)))
        self.assertGreaterEqual(len(calls), 3)
        self.assertTrue(all(t == len(self.data) for _d, t in calls))
        # Потоковое чтение чанками по 64 КБ.
        self.assertEqual(len(responses), 1)
        self.assertTrue(all(size == 65536 for size in responses[0].read_sizes))
        self.assertTrue(responses[0].closed)
        # Обращения: сначала SHA256SUMS.txt, затем установщик.
        self.assertEqual([r[0] for r in opener.requests], [CHECKSUMS_URL, INSTALLER_URL])

    def test_download_prunes_old_installers_and_parts(self) -> None:
        dest = os.path.join(self.tmp, "updates")
        os.makedirs(dest, exist_ok=True)
        old = os.path.join(dest, "DeckDeck-Setup-4.4.2.exe")
        old_part = os.path.join(dest, "DeckDeck-Setup-4.4.1.exe.part")
        other = os.path.join(dest, "notes.txt")
        for path, data in ((old, b"old"), (old_part, b"part"), (other, b"keep")):
            with open(path, "wb") as fh:
                fh.write(data)
        opener, _ = self._opener("")
        path = updater.download_update(self._release(checksums_url=None), dest_dir=dest, opener=opener)
        self.assertEqual(path, os.path.join(dest, INSTALLER_NAME))
        self.assertFalse(os.path.exists(old))
        self.assertFalse(os.path.exists(old_part))
        self.assertTrue(os.path.exists(other))
        self.assertEqual(sorted(os.listdir(dest)), sorted([INSTALLER_NAME, "notes.txt"]))

    def test_download_checksum_mismatch_removes_file(self) -> None:
        opener, _ = self._opener(f"{'0' * 64}  {INSTALLER_NAME}\n")
        dest = os.path.join(self.tmp, "updates")
        calls: list[tuple[int, int]] = []
        path = updater.download_update(
            self._release(), dest_dir=dest, progress=lambda d, t: calls.append((d, t)), opener=opener
        )
        self.assertIsNone(path)
        self.assertFalse(os.path.exists(os.path.join(dest, INSTALLER_NAME)))
        self.assertFalse(os.path.exists(os.path.join(dest, INSTALLER_NAME) + ".part"))
        self.assertTrue(calls)

    def test_download_checksum_entry_missing_returns_none(self) -> None:
        opener, _ = self._opener(f"{self.sha}  Other.exe\n")
        dest = os.path.join(self.tmp, "updates")
        path = updater.download_update(self._release(), dest_dir=dest, opener=opener)
        self.assertIsNone(path)
        self.assertFalse(os.path.exists(os.path.join(dest, INSTALLER_NAME)))
        self.assertEqual([r[0] for r in opener.requests], [CHECKSUMS_URL])

    def test_download_verify_false_skips_checksums(self) -> None:
        opener, _ = self._opener(f"{'0' * 64}  {INSTALLER_NAME}\n")
        dest = os.path.join(self.tmp, "updates")
        path = updater.download_update(self._release(), dest_dir=dest, opener=opener, verify=False)
        self.assertIsNotNone(path)
        self.assertEqual([r[0] for r in opener.requests], [INSTALLER_URL])

    def test_download_without_checksums_url(self) -> None:
        opener, _ = self._opener("")
        dest = os.path.join(self.tmp, "updates")
        path = updater.download_update(self._release(checksums_url=None), dest_dir=dest, opener=opener)
        self.assertEqual(path, os.path.join(dest, INSTALLER_NAME))
        assert path is not None
        with open(path, "rb") as fh:
            self.assertEqual(fh.read(), self.data)
        self.assertEqual([r[0] for r in opener.requests], [INSTALLER_URL])

    def test_download_unknown_total(self) -> None:
        calls: list[tuple[int, int]] = []

        def installer_route(req, timeout):
            return FakeResponse(self.data, headers={})

        opener = FakeOpener({INSTALLER_URL: installer_route})
        dest = os.path.join(self.tmp, "updates")
        path = updater.download_update(
            self._release(checksums_url=None),
            dest_dir=dest,
            progress=lambda d, t: calls.append((d, t)),
            opener=opener,
        )
        self.assertIsNotNone(path)
        self.assertEqual(calls[0], (0, 0))
        self.assertEqual(calls[-1], (len(self.data), 0))

    def test_download_http_error_and_read_error_cleanup(self) -> None:
        dest = os.path.join(self.tmp, "updates")
        bad_open = FakeOpener(errors={INSTALLER_URL: OSError("404")})
        self.assertIsNone(
            updater.download_update(self._release(checksums_url=None), dest_dir=dest, opener=bad_open)
        )
        self.assertFalse(os.path.exists(os.path.join(dest, INSTALLER_NAME)))
        self.assertFalse(os.path.exists(os.path.join(dest, INSTALLER_NAME) + ".part"))

        broken = FakeOpener({INSTALLER_URL: lambda req, timeout: BrokenResponse(b"x" * 70000)})
        self.assertIsNone(
            updater.download_update(self._release(checksums_url=None), dest_dir=dest, opener=broken)
        )
        self.assertFalse(os.path.exists(os.path.join(dest, INSTALLER_NAME)))
        self.assertFalse(os.path.exists(os.path.join(dest, INSTALLER_NAME) + ".part"))
        self.assertEqual(os.listdir(dest), [])

    def test_download_progress_exception_cleans_part(self) -> None:
        opener, _ = self._opener("")
        dest = os.path.join(self.tmp, "updates")

        def progress(_d, _t):
            raise RuntimeError("cancelled")

        path = updater.download_update(
            self._release(checksums_url=None), dest_dir=dest, progress=progress, opener=opener
        )
        self.assertIsNone(path)
        self.assertFalse(os.path.exists(os.path.join(dest, INSTALLER_NAME) + ".part"))

    def test_download_invalid_release(self) -> None:
        self.assertIsNone(updater.download_update(None, dest_dir=self.tmp))
        empty = updater.ReleaseInfo(version="4.5.0", tag="v4.5.0")
        self.assertIsNone(updater.download_update(empty, dest_dir=self.tmp))

    def test_default_updates_dir_uses_temp_env(self) -> None:
        with mock.patch.dict(os.environ, {"TEMP": self.tmp, "TMP": self.tmp}):
            expected_dir = os.path.join(self.tmp, "DeckDeck", "updates")
            self.assertEqual(updater.default_updates_dir(), expected_dir)
            opener, _ = self._opener("")
            path = updater.download_update(
                self._release(checksums_url=None), opener=opener
            )
            self.assertEqual(path, os.path.join(expected_dir, INSTALLER_NAME))
            assert path is not None
            self.assertTrue(os.path.isfile(path))

    def test_download_path_traversal_is_stripped(self) -> None:
        opener, _ = self._opener("")
        dest = os.path.join(self.tmp, "updates")
        rel = self._release(checksums_url=None, installer_name="..\\..\\evil.exe")
        path = updater.download_update(rel, dest_dir=dest, opener=opener)
        self.assertEqual(path, os.path.join(dest, "evil.exe"))
        self.assertTrue(os.path.isfile(os.path.join(dest, "evil.exe")))

    def test_download_portable_update_verifies_checksum(self) -> None:
        dest = os.path.join(self.tmp, "updates")
        os.makedirs(dest, exist_ok=True)
        with open(os.path.join(dest, INSTALLER_NAME), "wb") as fh:
            fh.write(b"old installer")
        portable_calls = []

        def portable_route(req, timeout):
            portable_calls.append(req.full_url)
            return FakeResponse(self.data, headers={"Content-Length": str(len(self.data))})

        opener = FakeOpener({
            PORTABLE_URL: portable_route,
            CHECKSUMS_URL: lambda req, timeout: FakeResponse(
                f"{'0' * 64}  {INSTALLER_NAME}\n{self.sha}  SteamDeckManager.exe\n".encode("utf-8")
            ),
        })
        path = updater.download_portable_update(
            self._release(), dest_dir=dest, opener=opener, progress=lambda d, t: None
        )
        self.assertEqual(path, os.path.join(dest, "SteamDeckManager.exe.new"))
        assert path is not None
        with open(path, "rb") as fh:
            self.assertEqual(fh.read(), self.data)
        self.assertEqual(portable_calls, [PORTABLE_URL])
        self.assertEqual([r[0] for r in opener.requests], [CHECKSUMS_URL, PORTABLE_URL])
        # старый установщик подчищен, .part не остался
        self.assertFalse(os.path.exists(os.path.join(dest, INSTALLER_NAME)))
        self.assertFalse(os.path.exists(path + ".part"))

    def test_download_portable_update_bad_checksum_or_missing_url(self) -> None:
        dest = os.path.join(self.tmp, "updates")
        opener = FakeOpener({
            PORTABLE_URL: lambda req, timeout: FakeResponse(self.data),
            CHECKSUMS_URL: lambda req, timeout: FakeResponse(("f" * 64 + "  SteamDeckManager.exe\n").encode()),
        })
        self.assertIsNone(updater.download_portable_update(self._release(), dest_dir=dest, opener=opener))
        self.assertFalse(os.path.exists(os.path.join(dest, "SteamDeckManager.exe.new")))
        no_portable = updater.ReleaseInfo(version="4.5.0", tag="v4.5.0", installer_url=INSTALLER_URL)
        self.assertIsNone(updater.download_portable_update(no_portable, dest_dir=dest))
        self.assertIsNone(updater.download_portable_update(None, dest_dir=dest))


class ThrottleTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.store = SettingsStore(os.path.join(self._tmp.name, "settings.json"))

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_should_check_and_mark_checked(self) -> None:
        self.assertTrue(updater.should_check(self.store))
        updater.mark_checked(self.store, now=1_000_000)
        self.assertEqual(self.store.get(updater.UPDATE_LAST_CHECK_KEY), 1_000_000)
        self.assertEqual(updater.DEFAULT_CHECK_TTL, 30 * 60)
        self.assertLessEqual(updater.PERIODIC_CHECK_INTERVAL_MS, 60 * 60 * 1000)
        self.assertFalse(updater.should_check(self.store, now=1_000_000))
        self.assertFalse(updater.should_check(self.store, now=1_000_000 + updater.DEFAULT_CHECK_TTL - 1))
        self.assertTrue(updater.should_check(self.store, now=1_000_000 + updater.DEFAULT_CHECK_TTL))
        self.assertTrue(updater.should_check(self.store, now=1_000_000 + updater.DEFAULT_CHECK_TTL + 5))
        # Часы «ушли назад» — разрешаем проверку, чтобы не застрять без обновлений.
        self.assertTrue(updater.should_check(self.store, now=1_000_000 - 10))
        # Свой TTL.
        self.assertTrue(updater.should_check(self.store, now=1_000_000 + 60, ttl=60))
        self.assertFalse(updater.should_check(self.store, now=1_000_000 + 59, ttl=60))

    def test_should_check_bad_value_and_broken_store(self) -> None:
        self.store.set(updater.UPDATE_LAST_CHECK_KEY, "не число")
        self.assertTrue(updater.should_check(self.store))

        class Broken:
            def get(self, *_a, **_k):
                raise RuntimeError("boom")

            def set(self, *_a, **_k):
                raise RuntimeError("boom")

        broken = Broken()
        self.assertTrue(updater.should_check(broken))
        updater.mark_checked(broken)  # не должен бросать
        updater.mark_checked(None)

    def test_should_check_ttl_zero(self) -> None:
        updater.mark_checked(self.store, now=5000)
        self.assertTrue(updater.should_check(self.store, now=5000, ttl=0))


class LaunchInstallerTests(unittest.TestCase):
    def test_launch_installer_injected_launcher(self) -> None:
        seen = []

        def launcher(path):
            seen.append(path)
            return True

        self.assertTrue(updater.launch_installer("C:/tmp/setup.exe", launcher=launcher))
        self.assertEqual(seen, ["C:/tmp/setup.exe"])
        self.assertFalse(updater.launch_installer("C:/tmp/setup.exe", launcher=lambda _p: False))
        self.assertFalse(updater.launch_installer(None, launcher=launcher))
        self.assertFalse(updater.launch_installer("", launcher=launcher))

    def test_launch_installer_real_branch(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            exe = os.path.join(tmp, "DeckDeck-Setup.exe")
            with open(exe, "wb") as fh:
                fh.write(b"MZ")
            with mock.patch.object(updater.subprocess, "Popen") as popen:
                self.assertTrue(updater.launch_installer(exe))
                popen.assert_called_once_with([exe])
            self.assertFalse(updater.launch_installer(os.path.join(tmp, "missing.exe")))
            with mock.patch.object(updater.subprocess, "Popen", side_effect=OSError("denied")):
                self.assertFalse(updater.launch_installer(exe))


class CleanupTests(unittest.TestCase):
    def test_cleanup_updates_dir_removes_only_installers_and_parts(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            dest = os.path.join(tmp, "updates")
            os.makedirs(dest)
            names = [
                "DeckDeck-Setup-4.4.2.exe",
                "DeckDeck-Setup-4.4.3.exe",
                "DeckDeck-Setup-4.5.0.exe.part",
                "notes.txt",
            ]
            for name in names:
                with open(os.path.join(dest, name), "wb") as fh:
                    fh.write(b"x")
            removed = updater.cleanup_updates_dir(
                dest, keep=("DeckDeck-Setup-4.4.3.exe",)
            )
            self.assertEqual(len(removed), 2)
            self.assertEqual(
                sorted(os.listdir(dest)), ["DeckDeck-Setup-4.4.3.exe", "notes.txt"]
            )
            self.assertEqual(updater.cleanup_updates_dir(os.path.join(tmp, "nope")), [])

    def test_cleanup_updates_dir_removes_empty_directory(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            dest = os.path.join(tmp, "updates")
            os.makedirs(dest)
            with open(os.path.join(dest, "DeckDeck-Setup-4.4.1.exe"), "wb") as fh:
                fh.write(b"x")
            removed = updater.cleanup_updates_dir(dest)
            self.assertEqual(len(removed), 1)
            self.assertFalse(os.path.exists(dest))

    def test_cleanup_updates_dir_ignores_remove_errors(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            old = os.path.join(tmp, "DeckDeck-Setup-4.4.1.exe")
            with open(old, "wb") as fh:
                fh.write(b"x")
            with mock.patch.object(updater.os, "remove", side_effect=PermissionError("locked")):
                self.assertEqual(updater.cleanup_updates_dir(tmp), [])
            self.assertTrue(os.path.isfile(old))

    def _make_mei(self, root: str, name: str, *, markers: bool, old: bool, now: float) -> str:
        path = os.path.join(root, name)
        os.makedirs(path)
        if markers:
            os.makedirs(os.path.join(path, "assets"))
            for fn in ("icon.ico", "icon.png"):
                with open(os.path.join(path, "assets", fn), "wb") as fh:
                    fh.write(b"x")
            os.makedirs(os.path.join(path, "paramiko-5.1.0.dist-info"))
            with open(os.path.join(path, "python311.dll"), "wb") as fh:
                fh.write(b"x")
        else:
            os.makedirs(os.path.join(path, "PySide6"))
        stamp = now - 7200 if old else now
        os.utime(path, (stamp, stamp))
        return path

    def test_cleanup_stale_mei(self) -> None:
        now = time.time()
        with tempfile.TemporaryDirectory() as tmp:
            old = self._make_mei(tmp, "_MEIold_deck", markers=True, old=True, now=now)
            current = self._make_mei(tmp, "_MEIcurrent", markers=True, old=True, now=now)
            fresh = self._make_mei(tmp, "_MEIfresh", markers=True, old=False, now=now)
            other = self._make_mei(tmp, "_MEIother", markers=False, old=True, now=now)
            plain_file = os.path.join(tmp, "_MEIfile")
            with open(plain_file, "wb") as fh:
                fh.write(b"x")
            os.utime(plain_file, (now - 7200, now - 7200))
            removed = updater.cleanup_stale_mei(
                tmp, current=current, min_age_sec=3600, now=now
            )
            self.assertEqual(removed, [old])
            self.assertFalse(os.path.exists(old))
            self.assertTrue(os.path.isdir(current))
            self.assertTrue(os.path.isdir(fresh))
            self.assertTrue(os.path.isdir(other))
            self.assertTrue(os.path.isfile(plain_file))
            self.assertEqual(updater.cleanup_stale_mei(os.path.join(tmp, "nope")), [])

    def test_is_installed_copy(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            exe = os.path.join(tmp, "SteamDeckManager.exe")
            with open(exe, "wb") as fh:
                fh.write(b"MZ")
            self.assertFalse(updater.is_installed_copy(exe))
            with open(os.path.join(tmp, "unins000.exe"), "wb") as fh:
                fh.write(b"MZ")
            self.assertTrue(updater.is_installed_copy(exe))
            self.assertFalse(updater.is_installed_copy(os.path.join(tmp, "missing", "x.exe")))


class PortableUpdateTests(unittest.TestCase):
    def test_runtime_kind(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            exe = os.path.join(tmp, "SteamDeckManager.exe")
            with open(exe, "wb") as fh:
                fh.write(b"MZ")
            self.assertEqual(updater.current_runtime_kind(exe), "portable")
            with open(os.path.join(tmp, "unins000.exe"), "wb") as fh:
                fh.write(b"MZ")
            self.assertEqual(updater.current_runtime_kind(exe), "installed")
        with mock.patch.object(updater.sys, "frozen", False, create=True):
            self.assertEqual(updater.current_runtime_kind(), "source")

    def test_build_portable_update_script(self) -> None:
        script = updater.build_portable_update_script(
            r"C:\Temp\a'b\SteamDeckManager.exe.new",
            r"C:\Games\Deck\SteamDeckManager.exe",
            4242,
            parent_pid=4241,
        )
        self.assertIn("$updatePids = @(4242, 4241)", script)
        self.assertIn("$procName = 'SteamDeckManager'", script)
        self.assertIn("Get-Process -Id $procId", script)
        self.assertIn("$newFile = 'C:\\Temp\\a''b\\SteamDeckManager.exe.new'", script)
        self.assertIn("Copy-Item -LiteralPath $newFile -Destination $stagedFile -Force", script)
        self.assertIn("$targetFile = 'C:\\Games\\Deck\\SteamDeckManager.exe'", script)
        self.assertIn("$stagedFile = $targetFile + '.new'", script)
        self.assertIn("$backupFile = $targetFile + '.old'", script)
        self.assertIn("Start-Process -FilePath $targetFile", script)
        self.assertIn("portable_update_error.txt", script)
        self.assertNotIn("a'b", script)
        # без parent_pid — только дочерний PID
        script2 = updater.build_portable_update_script("C:/n.exe", "C:/app/SteamDeckManager.exe", 5)
        self.assertIn("$updatePids = @(5, 0)", script2)

    def test_launch_portable_update_encodes_script(self) -> None:
        import base64
        seen = []
        ok = updater.launch_portable_update(
            r"C:\Temp\new.exe", r"C:\App\SteamDeckManager.exe", pid=777, launcher=seen.append
        )
        self.assertTrue(ok)
        self.assertEqual(len(seen), 1)
        cmd = seen[0]
        self.assertEqual(cmd[0], "powershell.exe")
        self.assertIn("-EncodedCommand", cmd)
        encoded = cmd[cmd.index("-EncodedCommand") + 1]
        script = base64.b64decode(encoded).decode("utf-16le")
        self.assertIn("$updatePids = @(777, ", script)
        self.assertIn("Move-Item", script)
        self.assertFalse(updater.launch_portable_update(None, "x"))
        self.assertFalse(updater.launch_portable_update("x", None))
        self.assertFalse(
            updater.launch_portable_update("x", "y", launcher=mock.Mock(side_effect=OSError("no ps")))
        )

    def test_launch_portable_update_popen_branch(self) -> None:
        with mock.patch.object(updater.subprocess, "Popen") as popen:
            self.assertTrue(updater.launch_portable_update("C:/t/new.exe", "C:/app/SteamDeckManager.exe", pid=1))
        args, kwargs = popen.call_args
        self.assertEqual(args[0][0], "powershell.exe")
        self.assertIn("stdin", kwargs)
        with mock.patch.object(updater.subprocess, "Popen", side_effect=OSError("no powershell")):
            self.assertFalse(updater.launch_portable_update("C:/t/new.exe", "C:/app/SteamDeckManager.exe", pid=1))


class NotesAndFormattingTests(unittest.TestCase):
    def test_clean_release_notes(self) -> None:
        raw = (
            "<!-- comment -->\n"
            "## Что нового\n\n"
            "- **Исправлено** обновление [DeckDeck](https://example.com)\n"
            "- `sudo` и *курсив*, ~~старое~~\n"
            "> цитата\n"
            "---\n"
            "<https://example.com/page>\n"
            "<b>жирный</b> текст\n"
        )
        cleaned = updater.clean_release_notes(raw)
        self.assertEqual(
            cleaned,
            "Что нового\n\n"
            "• Исправлено обновление DeckDeck\n"
            "• sudo и курсив, старое\n"
            "цитата\n"
            "\n"
            "https://example.com/page\n"
            "жирный текст",
        )
        self.assertNotIn("**", cleaned)
        self.assertNotIn("](", cleaned)
        self.assertNotIn("<!--", cleaned)
        self.assertEqual(updater.clean_release_notes(""), "")
        self.assertEqual(updater.clean_release_notes(None), "")
        self.assertEqual(updater.clean_release_notes("  \n\n  "), "")

    def test_clean_release_notes_collapses_blank_lines(self) -> None:
        self.assertEqual(updater.clean_release_notes("a\n\n\n\nb"), "a\n\nb")
        self.assertEqual(updater.clean_release_notes("строка  \nвторая"), "строка\nвторая")

    def test_format_release_date(self) -> None:
        self.assertEqual(updater.format_release_date("2026-12-30T10:20:30Z"), "30.12.2026")
        self.assertEqual(updater.format_release_date("2026-12-30T10:20:30+00:00"), "30.12.2026")
        self.assertEqual(updater.format_release_date("2026-12-30"), "30.12.2026")
        self.assertEqual(updater.format_release_date(""), "")
        self.assertEqual(updater.format_release_date(None), "")
        self.assertEqual(updater.format_release_date("не дата"), "не дата")

    def test_format_download_status(self) -> None:
        self.assertEqual(
            updater.format_download_status(512 * 1024, 1024 * 1024),
            "Скачивание обновления… 50% · 0.5 МБ",
        )
        self.assertEqual(
            updater.format_download_status(1024 * 1024, None),
            "Скачивание обновления… 1.0 МБ",
        )
        self.assertEqual(
            updater.format_download_status(0, 0),
            "Скачивание обновления… 0.0 МБ",
        )
        self.assertEqual(
            updater.format_download_status(2 * 1024 * 1024, 1024 * 1024),
            "Скачивание обновления… 100% · 2.0 МБ",
        )
        self.assertEqual(
            updater.format_download_status("bad", "bad"),
            "Скачивание обновления… 0.0 МБ",
        )


if __name__ == "__main__":
    unittest.main()
