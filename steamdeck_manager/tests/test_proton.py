"""Unit-тесты core.proton (SPEC_v11 §1.3): релизы GE-Proton с GitHub (mock
urllib), скачивание с SHA-512/прогрессом/отменой, валидация tar.gz и заливка
на Deck (fake SSH/SFTP), список инструментов Proton и mapping из config.vdf.
Без сети и реального Deck.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import posixpath
import shlex
import tarfile
import tempfile
import time
import unittest
import urllib.error
from unittest import mock

import paramiko

from steamdeck_manager.core import proton as proton_module
from steamdeck_manager.core.proton import (
    ProtonError,
    ProtonRelease,
    default_cache_dir,
    download_ge_proton,
    get_proton_mapping,
    install_ge_proton_from_file,
    list_proton_tools,
    proton_latest_release,
    remove_proton_tool,
)
from steamdeck_manager.tests.test_core import FakeSFTP

UA = "DeckDeck/4.0 (Steam Deck Manager)"
LATEST_URL = "https://api.github.com/repos/GloriousEggroll/proton-ge-custom/releases/latest"
MAIN_STEAM = "/home/deck/.local/share/Steam"
COMMON_DIR = f"{MAIN_STEAM}/steamapps/common"
COMPAT_DIR = f"{MAIN_STEAM}/compatibilitytools.d"
CONFIG_PATH = f"{MAIN_STEAM}/config/config.vdf"
X64_URL = (
    "https://github.com/GloriousEggroll/proton-ge-custom/releases/download/"
    "GE-Proton11-20/GE-Proton11-20-x86_64.tar.gz"
)
X64_SHA_URL = (
    "https://github.com/GloriousEggroll/proton-ge-custom/releases/download/"
    "GE-Proton11-20/GE-Proton11-20-x86_64.sha512sum"
)
AARCH64_URL = (
    "https://github.com/GloriousEggroll/proton-ge-custom/releases/download/"
    "GE-Proton11-20/GE-Proton11-20-aarch64.tar.gz"
)


# ---------------------------------------------------------------------------
# Mock HTTP
# ---------------------------------------------------------------------------

class _FakeHTTPResponse:
    def __init__(self, data: bytes = b"", status: int = 200, headers: dict | None = None) -> None:
        self._data = bytes(data)
        self._pos = 0
        self.status = status
        self.headers = dict(headers or {})

    def read(self, size: int = -1) -> bytes:
        if size is None or size < 0:
            chunk = self._data[self._pos:]
            self._pos = len(self._data)
            return chunk
        chunk = self._data[self._pos:self._pos + size]
        self._pos += len(chunk)
        return chunk

    def __enter__(self) -> "_FakeHTTPResponse":
        return self

    def __exit__(self, *exc) -> bool:
        return False


class _ChunkedResponse(_FakeHTTPResponse):
    def __init__(self, data: bytes, chunk_size: int = 16) -> None:
        super().__init__(data)
        self._chunk_size = chunk_size

    def read(self, size: int = -1) -> bytes:
        if size is None or size < 0 or size > self._chunk_size:
            size = self._chunk_size
        return super().read(size)


class _Web:
    """Подменить urllib.request.urlopen в core.proton обработчиком."""

    def __init__(self, handler) -> None:
        self.handler = handler
        self.requests: list[dict] = []
        self._patcher = None

    def __enter__(self) -> "_Web":
        def fake_urlopen(request, timeout=None):
            headers = {k.lower(): v for k, v in request.header_items()}
            self.requests.append(
                {"url": request.full_url, "headers": headers, "timeout": timeout, "method": request.get_method()}
            )
            result = self.handler(request, timeout)
            if isinstance(result, BaseException):
                raise result
            if isinstance(result, _FakeHTTPResponse):
                return result
            if isinstance(result, bytes):
                return _FakeHTTPResponse(result)
            if isinstance(result, str):
                return _FakeHTTPResponse(result.encode("utf-8"))
            return _FakeHTTPResponse(json.dumps(result).encode("utf-8"))

        self._patcher = mock.patch.object(
            proton_module.urllib.request, "urlopen", side_effect=fake_urlopen
        )
        self._patcher.start()
        return self

    def __exit__(self, *exc) -> bool:
        if self._patcher is not None:
            self._patcher.stop()
        return False

    @property
    def urls(self) -> list[str]:
        return [req["url"] for req in self.requests]


def _http_error(url: str, code: int) -> urllib.error.HTTPError:
    return urllib.error.HTTPError(url, code, "Error", {}, None)


# ---------------------------------------------------------------------------
# Фикстуры GitHub
# ---------------------------------------------------------------------------

HEX_SHA = "ab" * 64  # 128 hex-символов (валидная SHA-512)
HEX_SHA_UPPER = "AB" * 64


def _release_payload(
    *,
    tag: str = "GE-Proton11-20",
    size: int = 599302131,
    published: str = "2026-12-26T02:56:17Z",
    with_x64: bool = True,
    with_checksum: bool = True,
) -> dict:
    base = "https://github.com/GloriousEggroll/proton-ge-custom/releases/download"
    assets = [
        {
            "name": f"{tag}-aarch64.tar.gz",
            "size": 683076966,
            "browser_download_url": f"{base}/{tag}/{tag}-aarch64.tar.gz",
        },
        {
            "name": f"{tag}-aarch64.sha512sum",
            "size": 160,
            "browser_download_url": f"{base}/{tag}/{tag}-aarch64.sha512sum",
        },
    ]
    if with_x64:
        assets.append(
            {
                "name": f"{tag}-x86_64.tar.gz",
                "size": size,
                "browser_download_url": f"{base}/{tag}/{tag}-x86_64.tar.gz",
            }
        )
    if with_checksum:
        assets.append(
            {
                "name": f"{tag}-x86_64.sha512sum",
                "size": 159,
                "browser_download_url": f"{base}/{tag}/{tag}-x86_64.sha512sum",
            }
        )
    return {
        "tag_name": tag,
        "name": f"{tag} Released",
        "published_at": published,
        "assets": assets,
    }


def _github_handler(payload=None, checksum_text=None):
    payload = payload if payload is not None else _release_payload()
    checksum_text = checksum_text if checksum_text is not None else f"{HEX_SHA_UPPER}  GE-Proton11-20-x86_64.tar.gz\n"

    def handler(request, timeout):
        url = request.full_url
        if url == LATEST_URL:
            if isinstance(payload, BaseException):
                raise payload
            return payload
        if url.endswith(".sha512sum"):
            if isinstance(checksum_text, BaseException):
                raise checksum_text
            return checksum_text
        raise AssertionError(f"неожиданный URL: {url}")

    return handler


def _sha512(data: bytes) -> str:
    return hashlib.sha512(data).hexdigest()


# ---------------------------------------------------------------------------
# Fake SSH / SFTP / канал
# ---------------------------------------------------------------------------

def _ensure_dir(fake: FakeSFTP, path: str) -> None:
    parts = [p for p in path.split("/") if p]
    current = ""
    for part in parts:
        current = f"{current}/{part}"
        if current not in fake.entries:
            fake.add_dir(current)


class _FakeTarChannel:
    def __init__(self, exit_code: int = 0, stdout_chunks=(), stderr_chunks=(), exit_ready: bool = True) -> None:
        self.executed: str | None = None
        self.sent = bytearray()
        self.closed = False
        self.shutdown_write_calls = 0
        self._exit_code = exit_code
        self._exit_ready = exit_ready
        self._stdout = list(stdout_chunks)
        self._stderr = list(stderr_chunks)
        self.send_error: Exception | None = None
        self.events: list | None = None

    def exec_command(self, command: str) -> None:
        self.executed = command
        if self.events is not None:
            self.events.append(("channel_exec", command))

    def sendall(self, data: bytes) -> None:
        if self.send_error is not None:
            raise self.send_error
        self.sent.extend(data)

    def shutdown_write(self) -> None:
        self.shutdown_write_calls += 1

    def recv_ready(self) -> bool:
        return bool(self._stdout)

    def recv(self, size: int) -> bytes:
        return self._stdout.pop(0) if self._stdout else b""

    def recv_stderr_ready(self) -> bool:
        return bool(self._stderr)

    def recv_stderr(self, size: int) -> bytes:
        return self._stderr.pop(0) if self._stderr else b""

    def exit_status_ready(self) -> bool:
        return self._exit_ready

    def recv_exit_status(self) -> int:
        return self._exit_code

    def close(self) -> None:
        self.closed = True


class _FakeTransport:
    def __init__(self, channel=None, open_error: Exception | None = None) -> None:
        self.channel = channel
        self.open_error = open_error
        self.active = True
        self.open_calls: list[float | None] = []

    def is_active(self) -> bool:
        return self.active

    def open_session(self, timeout=None):
        self.open_calls.append(timeout)
        if self.open_error is not None:
            raise self.open_error
        return self.channel


class _FakeClient:
    def __init__(self, transport: _FakeTransport) -> None:
        self._transport = transport

    def get_transport(self) -> _FakeTransport:
        return self._transport


class _ProtonSSH:
    """Фейковый DeckSSH для proton.py: SFTP, exec и exec-канал с tar-потоком."""

    def __init__(
        self,
        sftp=None,
        channel: _FakeTarChannel | None = None,
        home: str = "/home/deck",
        exec_handler=None,
        exec_error: Exception | None = None,
        client_error: Exception | None = None,
        open_error: Exception | None = None,
        home_error: Exception | None = None,
        events: list | None = None,
    ) -> None:
        self.sftp = sftp
        self.channel = channel if channel is not None else _FakeTarChannel()
        self.channel.events = events
        self.events = events if events is not None else []
        self.home = home
        self.home_error = home_error
        self.exec_handler = exec_handler
        self.exec_error = exec_error
        self.client_error = client_error
        self.transport = _FakeTransport(self.channel, open_error)
        self.client = _FakeClient(self.transport)
        self.connected = True
        self.home_dir_calls = 0
        self.sftp_calls = 0
        self.exec_calls: list[tuple[str, float | None, str | None]] = []

    def home_dir(self) -> str:
        self.home_dir_calls += 1
        if self.home_error is not None:
            raise self.home_error
        return self.home

    def _get_sftp(self):
        self.sftp_calls += 1
        if self.sftp is None:
            raise RuntimeError("SFTP не ожидался")
        return self.sftp

    def exec(self, command: str, timeout=None, stdin_text=None):
        self.exec_calls.append((command, timeout, stdin_text))
        self.events.append(("exec", command))
        if self.exec_error is not None:
            raise self.exec_error
        if self.exec_handler is not None:
            result = self.exec_handler(command, timeout, stdin_text)
            if isinstance(result, BaseException):
                raise result
            return result
        from steamdeck_manager.core import CommandResult

        return CommandResult(command, "", "", 0)

    def _require_client(self):
        if self.client_error is not None:
            raise self.client_error
        return self.client


def _tar_entry(
    name: str,
    data: bytes = b"",
    *,
    type_: bytes = tarfile.REGTYPE,
    mode: int = 0o644,
    linkname: str = "",
) -> dict:
    return {"name": name, "data": data, "type": type_, "mode": mode, "linkname": linkname}


def _write_tar_gz(path: str, entries: list[dict]) -> str:
    with tarfile.open(path, "w:gz") as tf:
        for entry in entries:
            info = tarfile.TarInfo(entry["name"])
            info.type = entry.get("type", tarfile.REGTYPE)
            info.mode = entry.get("mode", 0o644)
            info.linkname = entry.get("linkname", "")
            if info.type == tarfile.REGTYPE:
                data = entry.get("data", b"")
                info.size = len(data)
                tf.addfile(info, io.BytesIO(data))
            else:
                tf.addfile(info)
    return path


ROOT = "GE-Proton11-20-x86_64"


def _valid_members(root: str = ROOT, prefix: str = "") -> list[dict]:
    return [
        _tar_entry(f"{prefix}{root}", type_=tarfile.DIRTYPE, mode=0o755),
        _tar_entry(f"{prefix}{root}/proton", b"#!/bin/sh\necho proton\n", mode=0o755),
        _tar_entry(f"{prefix}{root}/version", b"GE-Proton11-20\nsecond line\n"),
        _tar_entry(f"{prefix}{root}/files/bin/wine", b"WINE-BINARY", mode=0o755),
        _tar_entry(f"{prefix}{root}/link", type_=tarfile.SYMTYPE, linkname="files/bin/wine"),
        _tar_entry(f"{prefix}{root}/hard", type_=tarfile.LNKTYPE, linkname=f"{prefix}{root}/files/bin/wine"),
    ]


# ---------------------------------------------------------------------------
# proton_latest_release
# ---------------------------------------------------------------------------

class TestLatestRelease(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.cache = os.path.join(self._tmp.name, "cache")

    def test_release_assets_checksum_and_headers(self) -> None:
        with _Web(_github_handler()) as web:
            release = proton_latest_release(cache_dir=self.cache)
        self.assertEqual(release.tag, "GE-Proton11-20")
        self.assertEqual(release.name, "GE-Proton11-20-x86_64")  # без .tar.gz, не aarch64
        self.assertEqual(release.download_url, X64_URL)
        self.assertEqual(release.checksum_url, X64_SHA_URL)
        self.assertEqual(release.size_bytes, 599302131)
        self.assertEqual(release.published_at, "2026-12-26T02:56:17Z")
        self.assertEqual(release.sha512, HEX_SHA)  # hex, lower
        self.assertEqual(web.urls, [LATEST_URL, X64_SHA_URL])
        api_req, sha_req = web.requests
        self.assertEqual(api_req["headers"]["user-agent"], UA)
        self.assertEqual(api_req["headers"]["accept"], "application/vnd.github+json")
        self.assertEqual(api_req["timeout"], 12.0)
        self.assertEqual(sha_req["headers"]["user-agent"], UA)
        self.assertEqual(sha_req["headers"]["accept"], "application/octet-stream")
        # aarch64 не скачивался
        self.assertFalse(any("aarch64" in url for url in web.urls))

    def test_cache_6h_force_and_stale(self) -> None:
        with _Web(_github_handler()) as web:
            first = proton_latest_release(cache_dir=self.cache)
        self.assertEqual(len(web.requests), 2)
        cache_file = os.path.join(self.cache, "latest.json")
        self.assertTrue(os.path.isfile(cache_file))
        self.assertEqual(os.listdir(self.cache), ["latest.json"])
        with open(cache_file, "r", encoding="utf-8") as fh:
            raw = json.load(fh)
        self.assertIn("saved_at", raw)
        self.assertEqual(raw["tag"], "GE-Proton11-20")
        self.assertEqual(raw["sha512"], HEX_SHA)

        # свежий кэш → без сети
        with _Web(lambda r, t: self.fail("сеть не ожидалась")):
            second = proton_latest_release(cache_dir=self.cache)
        self.assertEqual(second, first)

        # force=True → сеть, кэш обновляется
        new_payload = _release_payload(tag="GE-Proton12-01", size=111)
        new_checksum = f"{'cd' * 64}  GE-Proton12-01-x86_64.tar.gz\n"
        with _Web(lambda r, t: new_payload if r.full_url == LATEST_URL else new_checksum) as web2:
            forced = proton_latest_release(force=True, cache_dir=self.cache)
        self.assertEqual(len(web2.requests), 2)
        self.assertEqual(forced.tag, "GE-Proton12-01")
        self.assertEqual(forced.name, "GE-Proton12-01-x86_64")
        self.assertEqual(forced.sha512, "cd" * 64)
        with _Web(lambda r, t: self.fail("сеть не ожидалась")):
            self.assertEqual(proton_latest_release(cache_dir=self.cache), forced)

        # устаревший кэш (7 ч) → снова сеть; при успехе кэш обновляется
        with open(cache_file, "r", encoding="utf-8") as fh:
            raw = json.load(fh)
        raw["saved_at"] = time.time() - 7 * 3600
        with open(cache_file, "w", encoding="utf-8") as fh:
            json.dump(raw, fh)
        with _Web(_github_handler()) as web3:
            refreshed = proton_latest_release(cache_dir=self.cache)
        self.assertEqual(len(web3.requests), 2)
        self.assertEqual(refreshed.tag, "GE-Proton11-20")
        # после успешного обновления кэш свежий
        with _Web(lambda r, t: self.fail("сеть не ожидалась")):
            self.assertEqual(proton_latest_release(cache_dir=self.cache), refreshed)

    def test_403_rate_limit_returns_stale_cache_or_error(self) -> None:
        # нет кэша + 403 → ProtonError с понятным текстом про лимит GitHub
        for code in (403, 429):
            with self.subTest(code=code):
                with _Web(lambda r, t, c=code: _http_error(LATEST_URL, c)):
                    with self.assertRaises(ProtonError) as ctx:
                        proton_latest_release(cache_dir=self.cache)
                message = str(ctx.exception)
                self.assertIn("GitHub", message)
                self.assertIn("лимит", message.lower())

        # готовим устаревший кэш
        with _Web(_github_handler()):
            cached = proton_latest_release(cache_dir=self.cache)
        cache_file = os.path.join(self.cache, "latest.json")
        with open(cache_file, "r", encoding="utf-8") as fh:
            raw = json.load(fh)
        raw["saved_at"] = time.time() - 10 * 3600
        with open(cache_file, "w", encoding="utf-8") as fh:
            json.dump(raw, fh)

        # 403 → устаревший кэш
        with _Web(lambda r, t: _http_error(LATEST_URL, 403)) as web:
            stale = proton_latest_release(cache_dir=self.cache)
        self.assertEqual(stale, cached)
        self.assertEqual(web.urls, [LATEST_URL])
        # force=True + 403 → всё равно устаревший кэш
        with _Web(lambda r, t: _http_error(LATEST_URL, 403)):
            self.assertEqual(proton_latest_release(force=True, cache_dir=self.cache), cached)

        # 403 на скачивании sha512sum при наличии кэша → кэш
        def rate_limited_checksum(request, timeout):
            if request.full_url == LATEST_URL:
                return _release_payload()
            return _http_error(request.full_url, 403)

        with _Web(rate_limited_checksum):
            self.assertEqual(proton_latest_release(cache_dir=self.cache), cached)

    def test_other_errors(self) -> None:
        for error in (
            urllib.error.URLError("no network"),
            TimeoutError("timed out"),
            _http_error(LATEST_URL, 500),
            _http_error(LATEST_URL, 404),
        ):
            with self.subTest(error=error):
                with _Web(lambda r, t, e=error: e):
                    with self.assertRaises(ProtonError):
                        proton_latest_release(cache_dir=self.cache)
                self.assertFalse(os.path.exists(os.path.join(self.cache, "latest.json")))

        for payload in (
            b"<html>not json</html>",
            [1, 2, 3],
            {"assets": []},  # нет tag_name
            {"tag_name": "GE-Proton1"},
            {"tag_name": "GE-Proton1", "assets": "oops"},
        ):
            with self.subTest(payload=payload):
                with _Web(lambda r, t, p=payload: p):
                    with self.assertRaises(ProtonError):
                        proton_latest_release(cache_dir=self.cache)

        # только aarch64 → ошибка про отсутствие x86_64-ассета
        with _Web(_github_handler(payload=_release_payload(with_x64=False))):
            with self.assertRaises(ProtonError) as ctx:
                proton_latest_release(cache_dir=self.cache)
            self.assertIn("x86_64", str(ctx.exception))

        # битый sha512sum
        for bad_checksum in (
            "not-a-hash  file\n",
            "abcd  file\n",  # короткий
            f"{'zz' * 64}  file\n",  # не hex
            "",
        ):
            with self.subTest(bad_checksum=bad_checksum):
                with _Web(_github_handler(checksum_text=bad_checksum)):
                    with self.assertRaises(ProtonError):
                        proton_latest_release(cache_dir=self.cache)

        # ассет без ссылки на скачивание
        payload = _release_payload()
        payload["assets"][2]["browser_download_url"] = ""
        payload["assets"][2]["url"] = ""
        with _Web(_github_handler(payload=payload)):
            with self.assertRaises(ProtonError):
                proton_latest_release(cache_dir=self.cache)

    def test_without_checksum_asset(self) -> None:
        payload = _release_payload(with_checksum=False)
        with _Web(_github_handler(payload=payload)) as web:
            release = proton_latest_release(cache_dir=self.cache)
        self.assertEqual(release.checksum_url, "")
        self.assertEqual(release.sha512, "")
        self.assertEqual(release.download_url, X64_URL)
        self.assertEqual(web.urls, [LATEST_URL])

    def test_default_cache_dir(self) -> None:
        local = os.path.join(self._tmp.name, "local")
        with mock.patch.dict(os.environ, {"LOCALAPPDATA": local}):
            expected = os.path.join(local, "SteamDeckManager", "cache", "proton")
            self.assertEqual(default_cache_dir(), expected)
            with _Web(_github_handler()):
                proton_latest_release()
            self.assertTrue(os.path.isfile(os.path.join(expected, "latest.json")))


# ---------------------------------------------------------------------------
# download_ge_proton
# ---------------------------------------------------------------------------

class TestDownloadGEProton(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = self._tmp.name

    def _release(self, data: bytes, **overrides) -> ProtonRelease:
        base = dict(
            tag="GE-Proton11-20",
            name="GE-Proton11-20-x86_64",
            download_url=X64_URL,
            sha512=_sha512(data),
            size_bytes=len(data),
        )
        base.update(overrides)
        return ProtonRelease(**base)

    def test_download_success_progress_and_sha512(self) -> None:
        payload = b"FAKE-GE-PROTON-ARCHIVE-" + bytes(range(256)) * 8
        release = self._release(payload)
        calls: list[tuple[int, int]] = []
        dest = os.path.join(self.dir, "nested", "downloads")
        resp = _FakeHTTPResponse(payload, headers={"Content-Length": str(len(payload))})
        with _Web(lambda r, t: resp) as web:
            path = download_ge_proton(release, dest, progress=lambda d, t: calls.append((d, t)))
        self.assertEqual(os.path.dirname(path), os.path.abspath(dest))
        self.assertEqual(os.path.basename(path), "GE-Proton11-20-x86_64.tar.gz")
        with open(path, "rb") as fh:
            self.assertEqual(fh.read(), payload)
        req = web.requests[0]
        self.assertEqual(req["url"], X64_URL)
        self.assertEqual(req["headers"]["user-agent"], UA)
        self.assertEqual(req["timeout"], 60.0)
        self.assertEqual(calls[0], (0, len(payload)))
        self.assertEqual(calls[-1], (len(payload), len(payload)))
        self.assertEqual([d for d, _ in calls], sorted(d for d, _ in calls))
        self.assertTrue(all(t == len(payload) for _, t in calls))

    def test_progress_total_fallbacks(self) -> None:
        payload = b"x" * 5000
        release = self._release(payload, size_bytes=12345)
        calls: list[tuple[int, int]] = []
        with _Web(lambda r, t: _FakeHTTPResponse(payload, headers={})):
            download_ge_proton(release, self.dir, progress=lambda d, t: calls.append((d, t)))
        self.assertEqual(calls[0], (0, 12345))  # size_bytes
        self.assertEqual(calls[-1], (len(payload), 12345))

        release2 = self._release(payload, size_bytes=0)
        calls2: list[tuple[int, int]] = []
        with _Web(lambda r, t: _FakeHTTPResponse(payload, headers={})):
            download_ge_proton(release2, os.path.join(self.dir, "d2"), progress=lambda d, t: calls2.append((d, t)))
        self.assertEqual(calls2[0], (0, 0))
        self.assertEqual(calls2[-1], (len(payload), 0))

    def test_sha512_mismatch_removes_file(self) -> None:
        payload = b"corrupted-archive"
        release = self._release(payload, sha512="00" * 64)
        dest = os.path.join(self.dir, "bad_sha")
        with _Web(lambda r, t: _FakeHTTPResponse(payload, headers={"Content-Length": str(len(payload))})):
            with self.assertRaises(ProtonError) as ctx:
                download_ge_proton(release, dest)
        self.assertTrue(str(ctx.exception).startswith("Контрольная сумма SHA-512 не совпала"))
        self.assertEqual(os.listdir(dest), [])  # файл удалён

        # пустой sha512 → проверка не выполняется
        release_ok = self._release(payload, sha512="")
        with _Web(lambda r, t: _FakeHTTPResponse(payload, headers={"Content-Length": str(len(payload))})):
            path = download_ge_proton(release_ok, os.path.join(self.dir, "no_sha"))
        self.assertTrue(os.path.isfile(path))

    def test_cancel_before_and_during(self) -> None:
        payload = b"Z" * 1000
        release = self._release(payload)
        cancel_event = mock.Mock()
        cancel_event.is_set.return_value = True
        with _Web(lambda r, t: self.fail("сеть не ожидалась")) as web:
            with self.assertRaises(ProtonError) as ctx:
                download_ge_proton(release, self.dir, cancel_event=cancel_event)
        self.assertEqual(str(ctx.exception), "Загрузка отменена")
        self.assertEqual(web.requests, [])

        dest = os.path.join(self.dir, "cancel_mid")
        calls: list[tuple[int, int]] = []

        class CancelAfterTwo:
            def is_set(self) -> bool:
                return len(calls) >= 2

        with _Web(lambda r, t: _ChunkedResponse(payload, chunk_size=32)):
            with self.assertRaises(ProtonError) as ctx2:
                download_ge_proton(
                    release, dest, progress=lambda d, t: calls.append((d, t)), cancel_event=CancelAfterTwo()
                )
        self.assertEqual(str(ctx2.exception), "Загрузка отменена")
        self.assertEqual(os.listdir(dest), [])  # частичный файл удалён
        self.assertGreaterEqual(len(calls), 2)
        self.assertLess(calls[-1][0], len(payload))

    def test_network_errors_cleanup(self) -> None:
        payload = b"data"
        release = self._release(payload)
        for error in (
            _http_error(X64_URL, 404),
            _http_error(X64_URL, 500),
            urllib.error.URLError("no network"),
            TimeoutError("timed out"),
            OSError("reset"),
        ):
            with self.subTest(error=error):
                dest = os.path.join(self.dir, "err")
                with _Web(lambda r, t, e=error: e):
                    with self.assertRaises(ProtonError):
                        download_ge_proton(release, dest)
                self.assertEqual(os.listdir(dest), [])

    def test_empty_response_and_invalid_args(self) -> None:
        release = self._release(b"")
        dest = os.path.join(self.dir, "empty")
        with _Web(lambda r, t: _FakeHTTPResponse(b"", headers={"Content-Length": "0"})):
            with self.assertRaises(ProtonError):
                download_ge_proton(release, dest)
        self.assertEqual(os.listdir(dest), [])

        with _Web(lambda r, t: self.fail("сеть не ожидалась")):
            with self.assertRaises(ProtonError):
                download_ge_proton(ProtonRelease("t", "n", ""), self.dir)
            with self.assertRaises(ProtonError):
                download_ge_proton(self._release(b"x"), "   ")

    def test_filename_sanitized(self) -> None:
        payload = b"data"
        release = self._release(payload, name="../evil/GE-Proton")
        dest = os.path.join(self.dir, "sanitize")
        with _Web(lambda r, t: _FakeHTTPResponse(payload, headers={"Content-Length": str(len(payload))})):
            path = download_ge_proton(release, dest)
        self.assertEqual(os.path.dirname(path), os.path.abspath(dest))
        self.assertTrue(os.path.basename(path).endswith(".tar.gz"))
        self.assertNotIn("..", os.path.basename(path))
        self.assertNotIn("/", os.path.basename(path))
        self.assertFalse(os.path.exists(os.path.join(self._tmp.name, "evil")))


# ---------------------------------------------------------------------------
# install_ge_proton_from_file
# ---------------------------------------------------------------------------

class TestInstallGEProtonFromFile(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = self._tmp.name

    def _archive(self, name: str = "ge.tar.gz", members: list[dict] | None = None, root: str = ROOT, prefix: str = "") -> str:
        path = os.path.join(self.dir, name)
        entries = members if members is not None else _valid_members(root, prefix)
        return _write_tar_gz(path, entries)

    def _make_ssh(self, home: str = "/home/deck", sftp=None, channel=None, events=None, **kwargs):
        fake_sftp = sftp if sftp is not None else FakeSFTP()
        ssh = _ProtonSSH(
            sftp=fake_sftp, channel=channel, home=home, events=events, **kwargs
        )
        return ssh, fake_sftp

    def test_success_upload_tar_stream_and_return_root(self) -> None:
        archive = self._archive()
        ssh, fake_sftp = self._make_ssh()
        root = install_ge_proton_from_file(ssh, archive)  # type: ignore[arg-type]
        self.assertEqual(root, ROOT)
        compat = COMPAT_DIR
        quoted = shlex.quote(compat)
        self.assertEqual(
            ssh.channel.executed,
            f"mkdir -p -- {quoted} && tar -xzf - -C {quoted}",
        )
        self.assertEqual(ssh.transport.open_calls, [600.0])
        self.assertEqual(ssh.channel.shutdown_write_calls, 1)
        self.assertTrue(ssh.channel.closed)
        with open(archive, "rb") as fh:
            self.assertEqual(bytes(ssh.channel.sent), fh.read())
        self.assertEqual(ssh.exec_calls, [])  # root не существовал — rm не нужен
        self.assertEqual(ssh.home_dir_calls, 1)
        self.assertEqual(ssh.sftp_calls, 1)

    def test_leading_dot_slash_and_custom_root(self) -> None:
        archive = self._archive("dot.tar.gz", root="GE-Proton9-1", prefix="./")
        ssh, _ = self._make_ssh()
        self.assertEqual(install_ge_proton_from_file(ssh, archive), "GE-Proton9-1")  # type: ignore[arg-type]

    def test_home_with_spaces_quotes_compat_dir(self) -> None:
        archive = self._archive()
        ssh, _ = self._make_ssh(home="/home/my deck")
        root = install_ge_proton_from_file(ssh, archive)  # type: ignore[arg-type]
        self.assertEqual(root, ROOT)
        compat = "/home/my deck/.local/share/Steam/compatibilitytools.d"
        quoted = shlex.quote(compat)
        self.assertIn("'", quoted)
        self.assertEqual(
            ssh.channel.executed, f"mkdir -p -- {quoted} && tar -xzf - -C {quoted}"
        )

    def test_sha512_validation(self) -> None:
        archive = self._archive()
        with open(archive, "rb") as fh:
            data = fh.read()
        good = _sha512(data)
        # несовпадение → ProtonError, SSH не трогаем
        ssh, fake_sftp = self._make_ssh()
        with self.assertRaises(ProtonError) as ctx:
            install_ge_proton_from_file(ssh, archive, expected_sha512="00" * 64)
        self.assertIn("SHA-512", str(ctx.exception))
        self.assertEqual(ssh.home_dir_calls, 0)
        self.assertEqual(ssh.sftp_calls, 0)
        self.assertEqual(ssh.transport.open_calls, [])
        self.assertIsNone(ssh.channel.executed)
        # совпадение (регистр не важен) → устанавливается
        ssh2, _ = self._make_ssh()
        self.assertEqual(install_ge_proton_from_file(ssh2, archive, expected_sha512=good.upper()), ROOT)  # type: ignore[arg-type]

    def test_existing_root_removed_before_extract(self) -> None:
        archive = self._archive()
        events: list = []
        fake = FakeSFTP()
        _ensure_dir(fake, f"{COMPAT_DIR}/{ROOT}")
        fake.add_file(f"{COMPAT_DIR}/{ROOT}/old.txt", b"old")
        ssh, _ = self._make_ssh(sftp=fake, events=events)
        root = install_ge_proton_from_file(ssh, archive)  # type: ignore[arg-type]
        self.assertEqual(root, ROOT)
        rm_cmd = f"rm -rf -- {shlex.quote(COMPAT_DIR + '/' + ROOT)}"
        self.assertEqual(len(ssh.exec_calls), 1)
        self.assertEqual(ssh.exec_calls[0][0], rm_cmd)
        self.assertEqual(ssh.exec_calls[0][1], 30.0)
        # rm выполнен ДО запуска распаковки (exec-канала)
        self.assertEqual(events[0], ("exec", rm_cmd))
        self.assertEqual(events[1][0], "channel_exec")
        self.assertEqual(events[1][1], ssh.channel.executed)
        self.assertEqual(bytes(ssh.channel.sent), open(archive, "rb").read())

    def test_existing_root_rm_failure_aborts(self) -> None:
        archive = self._archive()
        fake = FakeSFTP()
        _ensure_dir(fake, f"{COMPAT_DIR}/{ROOT}")
        from steamdeck_manager.core import CommandResult

        def handler(command, timeout, stdin_text):
            return CommandResult(command, "", "rm: Permission denied", 1)

        ssh, _ = self._make_ssh(sftp=fake, exec_handler=handler)
        with self.assertRaises(ProtonError) as ctx:
            install_ge_proton_from_file(ssh, archive)  # type: ignore[arg-type]
        message = str(ctx.exception)
        self.assertIn("Не удалось удалить существующую версию Proton", message)
        self.assertIn("Permission denied", message)
        self.assertEqual(ssh.transport.open_calls, [])
        self.assertIsNone(ssh.channel.executed)

    def test_tar_validation_rejects_unsafe_archives(self) -> None:
        cases = {
            "absolute": _valid_members() + [_tar_entry("/etc/evil", b"x")],
            "traversal": _valid_members() + [_tar_entry(f"{ROOT}/../../evil", b"x")],
            "backslash_traversal": _valid_members() + [_tar_entry("..\\evil", b"x")],
            "two_roots": _valid_members() + [_tar_entry("OtherRoot/proton", b"x")],
            "symlink_abs": _valid_members() + [_tar_entry(f"{ROOT}/badlink", type_=tarfile.SYMTYPE, linkname="/etc/passwd")],
            "symlink_dotdot": _valid_members() + [_tar_entry(f"{ROOT}/badlink", type_=tarfile.SYMTYPE, linkname="../outside")],
            "hardlink_abs": _valid_members() + [_tar_entry(f"{ROOT}/badhard", type_=tarfile.LNKTYPE, linkname="/etc/passwd")],
            "hardlink_dotdot": _valid_members() + [_tar_entry(f"{ROOT}/badhard", type_=tarfile.LNKTYPE, linkname=f"{ROOT}/../../outside")],
            "empty_linkname": _valid_members() + [_tar_entry(f"{ROOT}/badlink", type_=tarfile.SYMTYPE, linkname="")],
            "empty_archive": [],
            "only_dot": [_tar_entry(".", type_=tarfile.DIRTYPE)],
        }
        for name, members in cases.items():
            with self.subTest(case=name):
                archive = _write_tar_gz(os.path.join(self.dir, f"{name}.tar.gz"), members)
                ssh, fake_sftp = self._make_ssh()
                with self.assertRaises(ProtonError):
                    install_ge_proton_from_file(ssh, archive)  # type: ignore[arg-type]
                # локальная валидация — до любых SSH/SFTP-вызовов
                self.assertEqual(ssh.home_dir_calls, 0)
                self.assertEqual(ssh.sftp_calls, 0)
                self.assertEqual(ssh.transport.open_calls, [])
                self.assertIsNone(ssh.channel.executed)

    def test_symlink_with_internal_dotdot_allowed(self) -> None:
        # Реальный симлинк Wine из GE-Proton11-20-x86_64.tar.gz: относительный
        # linkname с «..», нормализующийся внутрь корня архива.
        member_path = (
            f"{ROOT}/files/share/default_pfx/drive_c/Program Files (x86)/"
            "Common Files/System/ADO/msado15.dll"
        )
        link = "../../../../../../../lib/wine/i386-windows/msado15.dll"
        expected_target = posixpath.normpath(
            posixpath.join(posixpath.dirname(member_path), link)
        )
        self.assertEqual(
            expected_target, f"{ROOT}/files/lib/wine/i386-windows/msado15.dll"
        )
        archive = self._archive(
            "wine_symlink.tar.gz",
            _valid_members() + [_tar_entry(member_path, type_=tarfile.SYMTYPE, linkname=link)],
        )
        ssh, _ = self._make_ssh()
        self.assertEqual(install_ge_proton_from_file(ssh, archive), ROOT)  # type: ignore[arg-type]
        self.assertEqual(bytes(ssh.channel.sent), open(archive, "rb").read())
        self.assertEqual(len(ssh.transport.open_calls), 1)

        # короткие внутренние «..» и ссылки на каталоги внутри root
        members2 = _valid_members() + [
            _tar_entry(f"{ROOT}/files/bin/link2", type_=tarfile.SYMTYPE, linkname="../lib/x"),
            _tar_entry(f"{ROOT}/sub/link3", type_=tarfile.SYMTYPE, linkname=".."),   # → ROOT
            _tar_entry(f"{ROOT}/sub/link4", type_=tarfile.SYMTYPE, linkname="."),    # → ROOT/sub
            _tar_entry(f"{ROOT}/link5", type_=tarfile.SYMTYPE, linkname="."),        # → ROOT
        ]
        archive2 = self._archive("wine_symlink2.tar.gz", members2)
        ssh2, _ = self._make_ssh()
        self.assertEqual(install_ge_proton_from_file(ssh2, archive2), ROOT)  # type: ignore[arg-type]

    def test_symlink_escaping_root_rejected(self) -> None:
        cases = {
            "too_many_dotdot": (f"{ROOT}/a/b", "../../../etc/passwd"),
            "sibling_outside": (f"{ROOT}/badlink", "../outside"),
            "two_up_from_sub": (f"{ROOT}/a/b", "../../outside"),
            "parent_of_root": (f"{ROOT}/badlink", ".."),
            "escape_to_archive_root": (f"{ROOT}/a/b", "../../.."),
            "absolute": (f"{ROOT}/badlink", "/etc/passwd"),
            "absolute_win": (f"{ROOT}/badlink", "C:/Windows/win.ini"),
            "absolute_backslash": (f"{ROOT}/badlink", "\\\\server\\share\\x"),
            "empty": (f"{ROOT}/badlink", ""),
        }
        for name, (member_name, link) in cases.items():
            with self.subTest(case=name):
                members = _valid_members() + [
                    _tar_entry(member_name, type_=tarfile.SYMTYPE, linkname=link)
                ]
                archive = _write_tar_gz(os.path.join(self.dir, f"bad_{name}.tar.gz"), members)
                ssh, _ = self._make_ssh()
                with self.assertRaises(ProtonError):
                    install_ge_proton_from_file(ssh, archive)  # type: ignore[arg-type]
                # локальная валидация — SSH/SFTP не трогаем
                self.assertEqual(ssh.home_dir_calls, 0)
                self.assertEqual(ssh.sftp_calls, 0)
                self.assertEqual(ssh.transport.open_calls, [])
                self.assertIsNone(ssh.channel.executed)

    def test_hardlink_dotdot_rules(self) -> None:
        # внутренние hardlink допустимы (linkname трактуется от корня архива)
        members = _valid_members() + [
            _tar_entry(f"{ROOT}/files/bin/wine2", type_=tarfile.LNKTYPE, linkname=f"{ROOT}/files/bin/wine"),
            _tar_entry(
                f"{ROOT}/files/bin/wine3",
                type_=tarfile.LNKTYPE,
                linkname=f"{ROOT}/files/../files/bin/wine",
            ),
        ]
        archive = self._archive("hardlinks_ok.tar.gz", members)
        ssh, _ = self._make_ssh()
        self.assertEqual(install_ge_proton_from_file(ssh, archive), ROOT)  # type: ignore[arg-type]

        bad_links = {
            "dotdot_up": "../outside",
            "dotdot_root_escape": f"{ROOT}/../../outside",
            "dotdot_parent": "..",
            "outside_without_dotdot": "outside",
            "absolute": "/etc/passwd",
            "absolute_win": "C:/Windows/win.ini",
            "backslash_dotdot": "..\\outside",
            "empty": "",
        }
        for name, link in bad_links.items():
            with self.subTest(case=name):
                bad_members = _valid_members() + [
                    _tar_entry(f"{ROOT}/badhard", type_=tarfile.LNKTYPE, linkname=link)
                ]
                archive_bad = _write_tar_gz(
                    os.path.join(self.dir, f"badhard_{name}.tar.gz"), bad_members
                )
                ssh2, _ = self._make_ssh()
                with self.assertRaises(ProtonError):
                    install_ge_proton_from_file(ssh2, archive_bad)  # type: ignore[arg-type]
                self.assertEqual(ssh2.home_dir_calls, 0)
                self.assertEqual(ssh2.sftp_calls, 0)
                self.assertEqual(ssh2.transport.open_calls, [])
                self.assertIsNone(ssh2.channel.executed)

    def test_broken_or_missing_archive(self) -> None:
        ssh, _ = self._make_ssh()
        with self.assertRaises(ProtonError):
            install_ge_proton_from_file(ssh, os.path.join(self.dir, "missing.tar.gz"))  # type: ignore[arg-type]
        with self.assertRaises(ProtonError):
            install_ge_proton_from_file(ssh, "")  # type: ignore[arg-type]
        bad = os.path.join(self.dir, "bad.tar.gz")
        with open(bad, "wb") as fh:
            fh.write(b"not a tar.gz at all")
        with self.assertRaises(ProtonError) as ctx:
            install_ge_proton_from_file(ssh, bad)  # type: ignore[arg-type]
        self.assertIn("tar.gz", str(ctx.exception))
        self.assertEqual(ssh.transport.open_calls, [])

    def test_upload_errors(self) -> None:
        archive = self._archive()
        # ненулевой exit code tar
        channel = _FakeTarChannel(exit_code=2, stderr_chunks=[b"gzip: invalid data\n"])
        ssh, _ = self._make_ssh(channel=channel)
        with self.assertRaises(ProtonError) as ctx:
            install_ge_proton_from_file(ssh, archive)  # type: ignore[arg-type]
        self.assertIn("gzip: invalid data", str(ctx.exception))
        self.assertTrue(channel.closed)

        # ошибка sendall (OSError) → DeckSSHError
        from steamdeck_manager.core import DeckSSHError

        channel2 = _FakeTarChannel()
        channel2.send_error = OSError("broken pipe")
        ssh2, _ = self._make_ssh(channel=channel2)
        with self.assertRaises(DeckSSHError) as ctx2:
            install_ge_proton_from_file(ssh2, archive)  # type: ignore[arg-type]
        self.assertTrue(channel2.closed)

        # ошибка open_session (OSError) → DeckSSHError
        ssh3, _ = self._make_ssh(open_error=OSError("open session failed"))
        with self.assertRaises(DeckSSHError):
            install_ge_proton_from_file(ssh3, archive)  # type: ignore[arg-type]

        # нет клиента → DeckConnectionError
        from steamdeck_manager.core import DeckConnectionError

        ssh4, _ = self._make_ssh(client_error=DeckConnectionError("нет соединения"))
        with self.assertRaises(DeckConnectionError):
            install_ge_proton_from_file(ssh4, archive)  # type: ignore[arg-type]

        # неактивный транспорт → DeckConnectionError
        ssh5, _ = self._make_ssh()
        ssh5.transport.active = False
        with self.assertRaises(DeckConnectionError):
            install_ge_proton_from_file(ssh5, archive)  # type: ignore[arg-type]

    def test_upload_timeout(self) -> None:
        archive = self._archive()
        channel = _FakeTarChannel(exit_ready=False)
        ssh, _ = self._make_ssh(channel=channel)
        with mock.patch.object(proton_module, "_UPLOAD_TIMEOUT", 0.05):
            with self.assertRaises(ProtonError) as ctx:
                install_ge_proton_from_file(ssh, archive)  # type: ignore[arg-type]
        self.assertIn("Превышено время ожидания", str(ctx.exception))
        self.assertTrue(channel.closed)

    def test_sftp_stat_error_on_existing_check(self) -> None:
        class _StatFailSFTP(FakeSFTP):
            def stat(self, path):
                if "compatibilitytools.d" in path:
                    raise PermissionError(13, "Permission denied", path)
                return super().stat(path)

        archive = self._archive()
        ssh, _ = self._make_ssh(sftp=_StatFailSFTP())
        with self.assertRaises(ProtonError):
            install_ge_proton_from_file(ssh, archive)  # type: ignore[arg-type]
        self.assertEqual(ssh.transport.open_calls, [])


# ---------------------------------------------------------------------------
# list_proton_tools / get_proton_mapping
# ---------------------------------------------------------------------------

def _make_fs_with_steam() -> FakeSFTP:
    fake = FakeSFTP()
    _ensure_dir(fake, f"{MAIN_STEAM}/steamapps/common")
    _ensure_dir(fake, f"{MAIN_STEAM}/compatibilitytools.d")
    return fake


class TestListProtonTools(unittest.TestCase):
    def _setup_tools(self) -> FakeSFTP:
        fake = _make_fs_with_steam()
        # Официальные
        _ensure_dir(fake, f"{COMMON_DIR}/Proton 9.0 (Beta)")
        fake.add_file(f"{COMMON_DIR}/Proton 9.0 (Beta)/proton", b"#!/bin/sh\n", mtime=1.0)
        fake.add_file(f"{COMMON_DIR}/Proton 9.0 (Beta)/version", b"Proton 9.0 (Beta) build 123\nsecond line\n")
        _ensure_dir(fake, f"{COMMON_DIR}/Proton Experimental")
        fake.add_file(f"{COMMON_DIR}/Proton Experimental/proton", b"#!/bin/sh\n")
        # без файла version → версия = имя
        # Кастомные
        _ensure_dir(fake, f"{COMPAT_DIR}/GE-Proton11-20")
        fake.add_file(f"{COMPAT_DIR}/GE-Proton11-20/proton", b"#!/bin/sh\n")
        fake.add_file(f"{COMPAT_DIR}/GE-Proton11-20/version", b"GE-Proton11-20\n")
        _ensure_dir(fake, f"{COMPAT_DIR}/GE-Proton10-4")
        fake.add_file(f"{COMPAT_DIR}/GE-Proton10-4/proton", b"#!/bin/sh\n")
        fake.add_file(f"{COMPAT_DIR}/GE-Proton10-4/version", b"  GE-Proton10-4  \nextra\n")
        _ensure_dir(fake, f"{COMPAT_DIR}/my-proton")
        fake.add_file(f"{COMPAT_DIR}/my-proton/proton", b"#!/bin/sh\n")
        # без version → версия = имя, kind = custom
        # Мусор (должен игнорироваться)
        fake.add_file(f"{COMMON_DIR}/ProtonNotes.txt", b"note")
        _ensure_dir(fake, f"{COMMON_DIR}/ProtonNoFile")  # нет файла proton
        _ensure_dir(fake, f"{COMMON_DIR}/SomeGame")
        fake.add_file(f"{COMMON_DIR}/SomeGame/proton", b"x")  # не Proton*
        _ensure_dir(fake, f"{COMPAT_DIR}/EmptyCustom")  # нет файла proton
        fake.add_file(f"{COMPAT_DIR}/readme.txt", b"text")
        return fake

    def _du_handler(self, commands: list):
        def handler(command, timeout, stdin_text):
            from steamdeck_manager.core import CommandResult

            commands.append(command)
            stdout = "\n".join(
                [
                    f"123456\t{COMMON_DIR}/Proton 9.0 (Beta)",
                    "garbage line without size",
                    f"999\t{COMPAT_DIR}/GE-Proton11-20",
                    "abc\t/bad",
                    "555 total",
                    "",
                ]
            )
            return CommandResult(command, stdout, "", 0)

        return handler

    def test_official_and_custom_tools_sorted_with_versions_and_sizes(self) -> None:
        fake = self._setup_tools()
        commands: list[str] = []
        ssh = _ProtonSSH(sftp=fake, exec_handler=self._du_handler(commands))
        tools = list_proton_tools(ssh)  # type: ignore[arg-type]
        self.assertEqual(
            [(t.name, t.kind, t.version) for t in tools],
            [
                ("Proton 9.0 (Beta)", "official", "Proton 9.0 (Beta) build 123"),
                ("Proton Experimental", "official", "Proton Experimental"),
                ("GE-Proton10-4", "ge", "GE-Proton10-4"),
                ("GE-Proton11-20", "ge", "GE-Proton11-20"),
                ("my-proton", "custom", "my-proton"),
            ],
        )
        # пути
        self.assertEqual(tools[0].path, f"{COMMON_DIR}/Proton 9.0 (Beta)")
        self.assertEqual(tools[2].path, f"{COMPAT_DIR}/GE-Proton10-4")
        # размеры из du (остальные 0)
        sizes = {t.name: t.size_bytes for t in tools}
        self.assertEqual(sizes["Proton 9.0 (Beta)"], 123456)
        self.assertEqual(sizes["GE-Proton11-20"], 999)
        self.assertEqual(sizes["Proton Experimental"], 0)
        self.assertEqual(sizes["my-proton"], 0)
        # один exec du -sb со всеми путями
        self.assertEqual(len(commands), 1)
        cmd = commands[0]
        self.assertTrue(cmd.startswith("du -sb -- "))
        for tool in tools:
            self.assertIn(shlex.quote(tool.path), cmd)
        self.assertEqual(ssh.exec_calls[0][1], 30.0)

    def test_du_failure_or_garbage_gives_zero_sizes(self) -> None:
        fake = self._setup_tools()
        ssh = _ProtonSSH(sftp=fake, exec_error=RuntimeError("du failed"))
        tools = list_proton_tools(ssh)  # type: ignore[arg-type]
        self.assertEqual(len(tools), 5)
        self.assertTrue(all(t.size_bytes == 0 for t in tools))

        from steamdeck_manager.core import CommandResult

        ssh2 = _ProtonSSH(
            sftp=fake, exec_handler=lambda c, t, s: CommandResult(c, "garbage\nno numbers here\n", "", 0)
        )
        tools2 = list_proton_tools(ssh2)  # type: ignore[arg-type]
        self.assertTrue(all(t.size_bytes == 0 for t in tools2))

    def test_no_directories_returns_empty_without_exec(self) -> None:
        fake = FakeSFTP()  # нет Steam-каталогов
        ssh = _ProtonSSH(sftp=fake)
        self.assertEqual(list_proton_tools(ssh), [])  # type: ignore[arg-type]
        self.assertEqual(ssh.exec_calls, [])  # du не запускался

        # есть только common без Proton / compat отсутствует
        fake2 = FakeSFTP()
        _ensure_dir(fake2, f"{COMMON_DIR}")
        fake2.add_file(f"{COMMON_DIR}/Game/proton", b"x")
        ssh2 = _ProtonSSH(sftp=fake2)
        self.assertEqual(list_proton_tools(ssh2), [])  # type: ignore[arg-type]

    def test_sftp_errors(self) -> None:
        class _BrokenSFTP(FakeSFTP):
            def listdir_attr(self, path):
                raise PermissionError(13, "Permission denied", path)

        fake = _BrokenSFTP()
        _ensure_dir(fake, MAIN_STEAM)
        ssh = _ProtonSSH(sftp=fake)
        with self.assertRaises(ProtonError):
            list_proton_tools(ssh)  # type: ignore[arg-type]

        ssh2 = _ProtonSSH(sftp=FakeSFTP(), home_error=RuntimeError("home failed"))
        with self.assertRaises(ProtonError):
            list_proton_tools(ssh2)  # type: ignore[arg-type]


def _config_vdf(
    mapping_entries: list[tuple[str, str]],
    *,
    include_section: bool = True,
) -> str:
    lines = ['"InstallConfigStore"', "{", '\t"Software"', "\t{", '\t\t"Valve"', "\t\t{", '\t\t\t"Steam"', "\t\t\t{"]
    lines.append('\t\t\t\t"Accounts"')
    lines.append("\t\t\t\t{")
    lines.append('\t\t\t\t\t"SteamUser"')
    lines.append("\t\t\t\t\t{")
    lines.append('\t\t\t\t\t\t"PersonaName"\t\t"deck"')
    lines.append("\t\t\t\t\t}")
    lines.append("\t\t\t\t}")
    if include_section:
        lines.append('\t\t\t\t"CompatToolMapping"')
        lines.append("\t\t\t\t{")
        for appid, name in mapping_entries:
            lines.append(f'\t\t\t\t\t"{appid}"')
            lines.append("\t\t\t\t\t{")
            if name is not None:
                lines.append(f'\t\t\t\t\t\t"name"\t\t"{name}"')
            lines.append('\t\t\t\t\t\t"config"\t\t""')
            lines.append('\t\t\t\t\t\t"priority"\t\t"250"')
            lines.append("\t\t\t\t\t}")
        # запись без name и пустой блок
        lines.append('\t\t\t\t\t"999"')
        lines.append("\t\t\t\t\t{")
        lines.append('\t\t\t\t\t\t"config"\t\t""')
        lines.append("\t\t\t\t\t}")
        lines.append("\t\t\t\t}")
    lines.append("\t\t\t}")
    lines.append("\t\t}")
    lines.append("\t}")
    lines.append("}")
    return "\n".join(lines) + "\n"


class TestGetMapping(unittest.TestCase):
    def test_mapping_parsed(self) -> None:
        fake = _make_fs_with_steam()
        _ensure_dir(fake, f"{MAIN_STEAM}/config")
        vdf = _config_vdf(
            [
                ("0", "GE-Proton11-20"),
                ("489830", "proton_experimental"),
                ("620", "GE-Proton10-4"),
                ("777", None),
            ]
        )
        fake.add_file(CONFIG_PATH, vdf.encode("utf-8"))
        ssh = _ProtonSSH(sftp=fake)
        mapping = get_proton_mapping(ssh)  # type: ignore[arg-type]
        self.assertEqual(
            mapping,
            {
                "0": "GE-Proton11-20",
                "489830": "proton_experimental",
                "620": "GE-Proton10-4",
            },
        )
        self.assertEqual(ssh.home_dir_calls, 1)
        self.assertEqual(ssh.sftp_calls, 1)

    def test_missing_file_or_section(self) -> None:
        # файла нет
        fake = _make_fs_with_steam()
        ssh = _ProtonSSH(sftp=fake)
        self.assertEqual(get_proton_mapping(ssh), {})  # type: ignore[arg-type]

        # нет секции CompatToolMapping
        fake.add_file(CONFIG_PATH, _config_vdf([], include_section=False).encode("utf-8"))
        self.assertEqual(get_proton_mapping(ssh), {})  # type: ignore[arg-type]

        # пустой/битый VDF
        fake.add_file(CONFIG_PATH, b"not a vdf {{{")
        self.assertEqual(get_proton_mapping(ssh), {})  # type: ignore[arg-type]

        # пустая секция
        fake.add_file(CONFIG_PATH, _config_vdf([]).encode("utf-8"))
        self.assertEqual(get_proton_mapping(ssh), {})  # type: ignore[arg-type]

    def test_sftp_errors(self) -> None:
        class _OpenFailSFTP(FakeSFTP):
            def open(self, path, mode="r", bufsize=-1):
                if "config.vdf" in path:
                    raise PermissionError(13, "Permission denied", path)
                return super().open(path, mode, bufsize)

        fake = _OpenFailSFTP()
        _ensure_dir(fake, f"{MAIN_STEAM}/config")
        ssh = _ProtonSSH(sftp=fake)
        with self.assertRaises(ProtonError):
            get_proton_mapping(ssh)  # type: ignore[arg-type]

        ssh2 = _ProtonSSH(sftp=FakeSFTP(), home_error=RuntimeError("home failed"))
        with self.assertRaises(ProtonError):
            get_proton_mapping(ssh2)  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# remove_proton_tool
# ---------------------------------------------------------------------------

class TestRemoveProtonTool(unittest.TestCase):
    def _setup_tool(self, name: str = "GE-Proton11-20"):
        fake = FakeSFTP()
        _ensure_dir(fake, f"{COMPAT_DIR}/{name}")
        fake.add_file(f"{COMPAT_DIR}/{name}/proton", b"#!/bin/sh\n")
        ssh = _ProtonSSH(sftp=fake, home="/home/deck")
        return ssh, fake, COMPAT_DIR

    def test_unsafe_names_rejected_before_ssh(self) -> None:
        fake = FakeSFTP()
        ssh = _ProtonSSH(sftp=fake)
        for bad in ("", "   ", ".", "..", "a/b", "../x", "a\\b", "x\x00y", None):
            with self.subTest(bad=bad):
                with self.assertRaises(ProtonError):
                    remove_proton_tool(ssh, bad, mapping={})  # type: ignore[arg-type]
        self.assertEqual(ssh.home_dir_calls, 0)
        self.assertEqual(ssh.sftp_calls, 0)
        self.assertEqual(ssh.exec_calls, [])

    def test_tool_not_found(self) -> None:
        ssh, _fake, _compat = self._setup_tool()
        with mock.patch.object(
            proton_module, "get_proton_mapping", side_effect=AssertionError("mapping не нужен")
        ):
            with self.assertRaises(ProtonError) as ctx:
                remove_proton_tool(ssh, "GE-Proton99-99")  # type: ignore[arg-type]
        self.assertIn("Не найден", str(ctx.exception))
        self.assertEqual(ssh.exec_calls, [])

        # официальный инструмент (не в compatibilitytools.d) → не найден
        with self.assertRaises(ProtonError) as ctx2:
            remove_proton_tool(ssh, "Proton 9.0", mapping={"0": "Proton 9.0"})  # type: ignore[arg-type]
        self.assertIn("Не найден", str(ctx2.exception))
        self.assertEqual(ssh.exec_calls, [])

    def test_tool_used_in_mapping_raises(self) -> None:
        ssh, fake, compat = self._setup_tool()
        mapping = {"0": "GE-Proton11-20", "100": "Other", "42": "GE-Proton11-20"}
        with self.assertRaises(ProtonError) as ctx:
            remove_proton_tool(ssh, "GE-Proton11-20", mapping=mapping)  # type: ignore[arg-type]
        self.assertEqual(
            str(ctx.exception),
            "Proton «GE-Proton11-20» используется (appid 0, 42) — сначала выберите другой в Steam",
        )
        self.assertEqual(ssh.exec_calls, [])
        self.assertIn(f"{compat}/GE-Proton11-20", fake.entries)  # не удалён

        # mapping=None → читается из config.vdf
        _ensure_dir(fake, f"{MAIN_STEAM}/config")
        fake.add_file(CONFIG_PATH, _config_vdf([("489830", "GE-Proton11-20")]).encode("utf-8"))
        with self.assertRaises(ProtonError) as ctx2:
            remove_proton_tool(ssh, "GE-Proton11-20")  # type: ignore[arg-type]
        self.assertEqual(
            str(ctx2.exception),
            "Proton «GE-Proton11-20» используется (appid 489830) — сначала выберите другой в Steam",
        )
        self.assertEqual(ssh.exec_calls, [])

        # mapping=None, но инструмент не используется → удаляется
        fake.add_file(CONFIG_PATH, _config_vdf([("0", "Other")]).encode("utf-8"))
        self.assertIsNone(remove_proton_tool(ssh, "GE-Proton11-20"))  # type: ignore[arg-type]
        self.assertEqual(len(ssh.exec_calls), 1)

    def test_success_rm_command(self) -> None:
        ssh, fake, compat = self._setup_tool()
        result = remove_proton_tool(ssh, "GE-Proton11-20", mapping={"0": "Other"})  # type: ignore[arg-type]
        self.assertIsNone(result)
        expected_cmd = f"rm -rf -- {shlex.quote(compat + '/GE-Proton11-20')}"
        self.assertEqual([c[0] for c in ssh.exec_calls], [expected_cmd])
        self.assertEqual(ssh.exec_calls[0][1], 30.0)

    def test_rm_failure_raises_proton_error(self) -> None:
        from steamdeck_manager.core import CommandResult

        ssh, _fake, _compat = self._setup_tool()
        ssh.exec_handler = lambda command, timeout, stdin: CommandResult(
            command, "", "rm: Permission denied", 1
        )
        with self.assertRaises(ProtonError) as ctx:
            remove_proton_tool(ssh, "GE-Proton11-20", mapping={"0": "Other"})  # type: ignore[arg-type]
        message = str(ctx.exception)
        self.assertIn("Не удалось удалить Proton", message)
        self.assertIn("Permission denied", message)

        ssh2, _f2, _c2 = self._setup_tool()
        ssh2.exec_error = paramiko.SSHException("channel error")
        with self.assertRaises(ProtonError) as ctx2:
            remove_proton_tool(ssh2, "GE-Proton11-20", mapping={"0": "Other"})  # type: ignore[arg-type]
        self.assertIn("Не удалось удалить Proton", str(ctx2.exception))

    def test_quoted_path_with_space_in_home(self) -> None:
        home = "/home/my deck"
        fake = FakeSFTP()
        _ensure_dir(fake, "/home")
        if home not in fake.entries:
            fake.add_dir(home)
        compat = f"{home}/.local/share/Steam/compatibilitytools.d"
        _ensure_dir(fake, f"{compat}/GE-Proton11-20")
        fake.add_file(f"{compat}/GE-Proton11-20/proton", b"#!/bin/sh\n")
        ssh = _ProtonSSH(sftp=fake, home=home)
        remove_proton_tool(ssh, "GE-Proton11-20", mapping={})  # type: ignore[arg-type]
        expected = f"rm -rf -- {shlex.quote(compat + '/GE-Proton11-20')}"
        self.assertEqual(ssh.exec_calls[0][0], expected)
        self.assertIn("'", expected)


if __name__ == "__main__":
    unittest.main()
