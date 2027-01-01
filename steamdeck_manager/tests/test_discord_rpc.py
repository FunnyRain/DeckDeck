"""Unit-тесты Discord Rich Presence (core.discord_rpc): кадры, activity, IPC, настройка."""

from __future__ import annotations

import io
import json
import os
import struct
import tempfile
import threading
import time
import unittest

from steamdeck_manager.core import discord_rpc as dr
from steamdeck_manager.core.discord_rpc import (
    DiscordRPC,
    DiscordRPCError,
    MAX_FRAME_BYTES,
    OP_CLOSE,
    OP_FRAME,
    OP_HANDSHAKE,
    build_activity,
    build_activity_payload,
    build_handshake,
    client_id_from_settings,
    pack_frame,
    pipe_paths,
    read_frame,
    rpc_enabled,
    set_rpc_enabled,
    unpack_frame,
)
from steamdeck_manager.core.settings import SettingsStore


class _MemStore:
    def __init__(self, data=None):
        self.data = dict(data or {})

    def get(self, key, default=None):
        return self.data.get(key, default)

    def set(self, key, value):
        self.data[str(key)] = value


class _FakeStream:
    """Двунаправленный поток в памяти: отдаёт заранее заданные байты, копит записанные."""

    def __init__(self, incoming: bytes = b"") -> None:
        self.incoming = bytearray(incoming)
        self.writes: list[bytes] = []
        self.buf = bytearray()
        self.closed = False
        self.flushed = 0
        self.fail_write = False

    def write(self, data) -> int:
        if self.fail_write:
            raise OSError("pipe broken")
        chunk = bytes(data)
        self.writes.append(chunk)
        self.buf.extend(chunk)
        return len(chunk)

    def read(self, n: int = -1) -> bytes:
        if n is None or n < 0:
            n = len(self.incoming)
        take = min(int(n), len(self.incoming))
        out = bytes(self.incoming[:take])
        del self.incoming[:take]
        return out

    def flush(self) -> None:
        self.flushed += 1

    def close(self) -> None:
        self.closed = True


def _written_frames(stream: _FakeStream) -> list[tuple[int, dict]]:
    data = bytes(stream.buf)
    frames: list[tuple[int, dict]] = []
    pos = 0
    while pos + 8 <= len(data):
        op, length = struct.unpack_from("<II", data, pos)
        body = data[pos + 8:pos + 8 + length]
        frames.append((op, json.loads(body.decode("utf-8"))))
        pos += 8 + length
    return frames


def _ready_frame() -> bytes:
    return pack_frame(
        OP_FRAME,
        {"cmd": "DISPATCH", "evt": "READY", "data": {"user": {"id": "1", "username": "tester"}}},
    )


class FrameTests(unittest.TestCase):
    def test_pack_frame_header_and_json(self):
        payload = {"cmd": "SET_ACTIVITY", "text": "Привет", "n": 1}
        data = pack_frame(OP_FRAME, payload)
        op, length = struct.unpack_from("<II", data, 0)
        self.assertEqual(op, 1)
        self.assertEqual(length, len(data) - 8)
        body = data[8:]
        self.assertEqual(json.loads(body.decode("utf-8")), payload)
        # кириллица не экранируется в \uXXXX
        self.assertNotIn(b"\\u", body)
        self.assertIn("Привет".encode("utf-8"), body)

    def test_roundtrip_various_frames(self):
        cases = [
            (OP_HANDSHAKE, {"v": 1, "client_id": "1234567890"}),
            (OP_FRAME, {"cmd": "SET_ACTIVITY", "args": {"pid": 5, "activity": None}, "nonce": "abc"}),
            (OP_CLOSE, {}),
            (4, {"evt": "PONG", "data": {"nested": [1, 2, {"k": "v"}]}}),
        ]
        for op, payload in cases:
            with self.subTest(op=op):
                self.assertEqual(unpack_frame(pack_frame(op, payload)), (op, payload))

    def test_pack_frame_rejects_bad_input(self):
        with self.assertRaises(ValueError):
            pack_frame(1, ["not", "dict"])
        with self.assertRaises(ValueError):
            pack_frame(1, "text")
        with self.assertRaises(ValueError):
            pack_frame(-1, {})
        with self.assertRaises(ValueError):
            pack_frame(2 ** 32, {})
        with self.assertRaises(ValueError):
            pack_frame("bad", {})
        with self.assertRaises(ValueError):
            pack_frame(True, {})
        with self.assertRaises(ValueError):
            pack_frame(1, {"bad": object()})

    def test_unpack_frame_errors(self):
        good = pack_frame(OP_FRAME, {"a": 1})
        bad_cases = [
            b"",
            b"\x01\x00\x00\x00",
            good[:-1],
            good + b"x",
            struct.pack("<II", 1, 3) + b"{x}",          # битый JSON
            struct.pack("<II", 1, 2) + b"[]",           # JSON не объект
            struct.pack("<II", 1, MAX_FRAME_BYTES + 1),  # слишком большой кадр
        ]
        for data in bad_cases:
            with self.subTest(data=data[:16]):
                with self.assertRaises(DiscordRPCError):
                    unpack_frame(data)
        with self.assertRaises(DiscordRPCError):
            unpack_frame("not bytes")  # type: ignore[arg-type]

    def test_read_frame_from_stream_and_chunked_stream(self):
        stream = io.BytesIO(pack_frame(0, {"v": 1}) + pack_frame(1, {"a": "б"}))
        self.assertEqual(read_frame(stream), (0, {"v": 1}))
        self.assertEqual(read_frame(stream), (1, {"a": "б"}))
        with self.assertRaises(DiscordRPCError):
            read_frame(stream)

        class Chunked:
            def __init__(self, data):
                self.data = data
                self.pos = 0

            def read(self, n):
                chunk = self.data[self.pos:self.pos + min(1, n)]
                self.pos += len(chunk)
                return chunk

        chunked = Chunked(pack_frame(1, {"x": "yy"}))
        self.assertEqual(read_frame(chunked), (1, {"x": "yy"}))

    def test_pipe_paths_and_handshake(self):
        paths = pipe_paths()
        self.assertEqual(len(paths), 10)
        self.assertEqual(paths[0], r"\\.\pipe\discord-ipc-0")
        self.assertEqual(paths[9], r"\\.\pipe\discord-ipc-9")
        self.assertEqual(build_handshake(" 12345 "), {"v": 1, "client_id": "12345"})
        self.assertEqual(build_handshake(None), {"v": 1, "client_id": ""})


class ActivityTests(unittest.TestCase):
    def test_build_activity_connected_full(self):
        status = {
            "battery_percent": 76.4,
            "battery_status": "Charging",
            "session_mode": "gaming",
            "hostname": "deck",
        }
        act = build_activity(status, "Hades", now=1700000000)
        # Сверху «Играет в Hades» (type Playing + name), ниже — другая информация
        self.assertEqual(act["type"], 0)
        self.assertEqual(act["name"], "Hades")
        self.assertEqual(act["details"], "DeckDeck — управление Steam Deck")
        self.assertIn("76%", act["state"])
        self.assertIn("заряжается", act["state"])
        self.assertIn("Игровой режим", act["state"])
        self.assertEqual(act["timestamps"], {"start": 1700000000})
        self.assertEqual(act["assets"]["large_image"], "deckdeck")
        self.assertEqual(act["assets"]["large_text"], "DeckDeck")
        self.assertFalse(act["instance"])
        # Кнопка «Установить DeckDeck» внизу карточки
        self.assertEqual(
            act["buttons"],
            [{"label": "Установить DeckDeck", "url": "https://github.com/FunnyRain/DeckDeck/releases/latest"}],
        )

    def test_build_activity_type_and_name_override(self):
        # Название игры становится именем активности: Discord показывает «Играет в <игра>».
        act = build_activity({"battery_percent": 80}, "Mixtape", now=1)
        self.assertEqual(act["type"], 0)
        self.assertEqual(act["name"], "Mixtape")
        self.assertEqual(act["details"], "DeckDeck — управление Steam Deck")
        # Без запущенной игры сверху «Играет в Steam Deck»
        self.assertEqual(build_activity({}, "", now=1)["name"], "Steam Deck")
        self.assertEqual(build_activity({}, "", now=1, name_override="   ")["name"], "Steam Deck")
        # Явный override важнее названия игры
        self.assertEqual(
            build_activity({}, "Mixtape", now=1, name_override="Steam Deck")["name"], "Steam Deck"
        )
        # Кнопка настраивается; без URL кнопка не отправляется
        custom = build_activity({}, "", now=1, button_label="Install", button_url="https://example.com/app")
        self.assertEqual(custom["buttons"], [{"label": "Install", "url": "https://example.com/app"}])
        self.assertNotIn("buttons", build_activity({}, "", now=1, button_url=""))
        self.assertNotIn("buttons", build_activity({}, "", now=1, button_url="ftp://bad"))
        # Внешняя картинка игры (URL Steam CDN) передаётся как large_image;
        # Discord сам преобразует её в mp:external/... и показывает обложку.
        cover = "https://cdn.cloudflare.steamstatic.com/steam/apps/2582320/capsule_616x353.jpg"
        with_cover = build_activity(
            {"battery_percent": 55}, "Mixtape", now=1, large_image=cover, large_text="Mixtape"
        )
        self.assertEqual(with_cover["assets"]["large_image"], cover)
        self.assertEqual(with_cover["assets"]["large_text"], "Mixtape")
        self.assertEqual(with_cover["name"], "Mixtape")
        # допустимые типы: 0, 2, 3, 5; остальное превращается в 0
        self.assertEqual(build_activity({}, "", now=1, activity_type=2)["type"], 2)
        self.assertEqual(build_activity({}, "", now=1, activity_type=5)["type"], 5)
        self.assertEqual(build_activity({}, "", now=1, activity_type=4)["type"], 0)
        self.assertEqual(build_activity({}, "", now=1, activity_type="bad")["type"], 0)

    def test_build_activity_desktop_no_game(self):
        act = build_activity({"battery_percent": 42, "session_mode": "desktop"}, "", now=10)
        self.assertEqual(act["details"], "DeckDeck — управление Steam Deck")
        self.assertIn("Батарея 42%", act["state"])
        self.assertIn("Рабочий стол", act["state"])
        self.assertNotIn("заряжается", act["state"])

    def test_build_activity_disconnected(self):
        act = build_activity({"battery_percent": 50, "session_mode": "gaming"}, "", connected=False, now=1)
        self.assertEqual(act["state"], "Steam Deck не подключён")
        self.assertEqual(act["details"], "DeckDeck — управление Steam Deck")
        # connected=False можно передать и в самом статусе
        act2 = build_activity({"connected": False, "battery_percent": 50}, "")
        self.assertEqual(act2["state"], "Steam Deck не подключён")

    def test_build_activity_fallback_and_start_ts(self):
        act = build_activity({}, "", now=5)
        self.assertEqual(act["state"], "Steam Deck")
        self.assertEqual(act["timestamps"]["start"], 5)
        act2 = build_activity({"hostname": "steamdeck"}, "", now=5, start_ts=1234)
        self.assertEqual(act2["state"], "Steam Deck · steamdeck")
        self.assertEqual(act2["timestamps"]["start"], 1234)
        act3 = build_activity(None, None, now="bad")
        self.assertEqual(act3["details"], "DeckDeck — управление Steam Deck")
        self.assertIsInstance(act3["timestamps"]["start"], int)

    def test_build_activity_sanitizes_values(self):
        act = build_activity(
            {"battery_percent": "abc", "session_mode": "weird"},
            "Игра " * 100,
            now=1,
        )
        self.assertLessEqual(len(act["name"]), 128)
        self.assertTrue(act["name"].endswith("…"))
        self.assertEqual(act["details"], "DeckDeck — управление Steam Deck")
        self.assertLessEqual(len(act["details"]), 128)
        self.assertEqual(act["state"], "Steam Deck")
        self.assertLessEqual(len(act["state"]), 128)
        self.assertEqual(build_activity({"battery_percent": 150}, "", now=1)["state"], "Батарея 100%")
        self.assertEqual(build_activity({"battery_percent": -5}, "", now=1)["state"], "Батарея 0%")
        self.assertEqual(build_activity({"battery_percent": True}, "", now=1)["state"], "Steam Deck")

    def test_build_activity_payload(self):
        activity = {"details": "Играет в Hades", "state": "Батарея 50%"}
        payload = build_activity_payload(activity, pid=42, nonce="fixed")
        self.assertEqual(payload["cmd"], "SET_ACTIVITY")
        self.assertEqual(payload["args"], {"pid": 42, "activity": activity})
        self.assertEqual(payload["nonce"], "fixed")
        cleared = build_activity_payload(None, pid=7)
        self.assertEqual(cleared["cmd"], "SET_ACTIVITY")
        self.assertEqual(cleared["args"], {"pid": 7, "activity": None})
        self.assertTrue(cleared["nonce"])
        other = build_activity_payload(None, pid=7)
        self.assertNotEqual(cleared["nonce"], other["nonce"])
        default = build_activity_payload(activity)
        self.assertIsInstance(default["args"]["pid"], int)
        self.assertGreater(default["args"]["pid"], 0)


class DiscordRPCTests(unittest.TestCase):
    def test_disabled_without_client_id(self):
        opened: list[str] = []

        def pipe_open(path):
            opened.append(path)
            return _FakeStream(_ready_frame())

        rpc = DiscordRPC("", pipe_open=pipe_open, pid=1)
        self.assertFalse(rpc.enabled)
        self.assertFalse(rpc.connect())
        self.assertFalse(rpc.set_activity({"details": "x"}))
        self.assertFalse(rpc.clear())
        self.assertEqual(opened, [])
        self.assertFalse(rpc.connected)
        rpc.close()
        self.assertFalse(rpc.connected)

    def test_connect_tries_pipes_until_success(self):
        opened: list[str] = []
        streams: list[_FakeStream] = []

        def pipe_open(path):
            opened.append(path)
            if path.endswith("2"):
                stream = _FakeStream(_ready_frame())
                streams.append(stream)
                return stream
            raise FileNotFoundError(path)

        rpc = DiscordRPC("1234567890", pipe_open=pipe_open, pid=77)
        self.assertTrue(rpc.enabled)
        self.assertTrue(rpc.connect())
        self.assertTrue(rpc.connected)
        self.assertEqual(opened, [pipe_paths()[0], pipe_paths()[1], pipe_paths()[2]])
        self.assertEqual(rpc.user, {"id": "1", "username": "tester"})
        self.assertEqual(rpc.ready_payload["evt"], "READY")
        stream = streams[0]
        frames = _written_frames(stream)
        self.assertEqual(frames, [(OP_HANDSHAKE, {"v": 1, "client_id": "1234567890"})])
        self.assertGreaterEqual(stream.flushed, 1)
        # повторный connect не открывает новые pipe
        self.assertTrue(rpc.connect())
        self.assertEqual(len(opened), 3)
        rpc.close()
        self.assertTrue(stream.closed)
        self.assertFalse(rpc.connected)

    def test_connect_all_fail_silently(self):
        calls: list[str] = []

        def pipe_open(path):
            calls.append(path)
            raise OSError("no discord")

        rpc = DiscordRPC("42", pipe_open=pipe_open)
        self.assertFalse(rpc.connect())
        self.assertFalse(rpc.connected)
        self.assertFalse(rpc.set_activity({"details": "x"}))
        self.assertEqual(len(calls), 20)  # 10 при connect + 10 при попытке set_activity
        rpc.close()  # безопасно без соединения

    def test_connect_bad_or_empty_response_fails_cleanly(self):
        streams: list[_FakeStream] = []

        def pipe_open(path):
            stream = _FakeStream(b"")  # Discord молчит / закрыл pipe
            streams.append(stream)
            return stream

        rpc = DiscordRPC("42", pipe_open=pipe_open)
        self.assertFalse(rpc.connect())
        self.assertTrue(streams)
        self.assertTrue(all(s.closed for s in streams))
        self.assertFalse(rpc.connected)

        # неверный opcode ответа (не OP_FRAME)
        bad = _FakeStream(pack_frame(OP_CLOSE, {"evt": "CLOSE"}))
        rpc2 = DiscordRPC("42", pipe_open=lambda path: bad, paths=["p"])
        self.assertFalse(rpc2.connect())
        self.assertTrue(bad.closed)

    def test_set_activity_clear_close_flow(self):
        stream = _FakeStream(_ready_frame())
        opened: list[str] = []
        rpc = DiscordRPC(
            "42",
            pipe_open=lambda path: opened.append(path) or stream,
            pid=99,
            paths=["\\\\.\\pipe\\discord-ipc-0"],
        )
        self.assertTrue(rpc.connect())
        activity = {"details": "Играет в Hades", "state": "Батарея 50%"}
        self.assertTrue(rpc.set_activity(activity))
        self.assertTrue(rpc.set_activity(activity, nonce="fixed"))
        self.assertTrue(rpc.set_activity(None))
        self.assertTrue(rpc.clear())
        frames = _written_frames(stream)
        self.assertEqual([op for op, _ in frames], [OP_HANDSHAKE, OP_FRAME, OP_FRAME, OP_FRAME, OP_FRAME])
        body = frames[1][1]
        self.assertEqual(body["cmd"], "SET_ACTIVITY")
        self.assertEqual(body["args"], {"pid": 99, "activity": activity})
        self.assertTrue(body["nonce"])
        self.assertEqual(frames[2][1]["nonce"], "fixed")
        self.assertEqual(frames[3][1]["args"], {"pid": 99, "activity": None})
        self.assertEqual(frames[4][1]["args"]["activity"], None)
        self.assertNotEqual(frames[3][1]["nonce"], frames[4][1]["nonce"])

        rpc.close()
        frames = _written_frames(stream)
        self.assertEqual(frames[-1], (OP_CLOSE, {}))
        self.assertTrue(stream.closed)
        self.assertFalse(rpc.connected)
        self.assertIsNone(rpc.ready_payload)
        self.assertIsNone(rpc.user)
        rpc.close()  # повторно безопасно
        self.assertEqual(len(_written_frames(stream)), len(frames))
        self.assertEqual(opened, ["\\\\.\\pipe\\discord-ipc-0"])

    def test_set_activity_auto_connects(self):
        stream = _FakeStream(_ready_frame())
        rpc = DiscordRPC("42", pipe_open=lambda path: stream, pid=5, paths=["p"])
        self.assertFalse(rpc.connected)
        self.assertTrue(rpc.set_activity({"details": "auto"}))
        self.assertTrue(rpc.connected)
        frames = _written_frames(stream)
        self.assertEqual([op for op, _ in frames], [OP_HANDSHAKE, OP_FRAME])
        self.assertEqual(frames[1][1]["args"]["activity"], {"details": "auto"})
        rpc.close()

    def test_clear_without_connection_returns_false_without_connecting(self):
        opened: list[str] = []
        rpc = DiscordRPC("42", pipe_open=lambda path: opened.append(path) or _FakeStream(_ready_frame()))
        self.assertFalse(rpc.clear())
        self.assertEqual(opened, [])

    def test_write_failure_is_silent_and_disconnects(self):
        stream = _FakeStream(_ready_frame())
        rpc = DiscordRPC("42", pipe_open=lambda path: stream, pid=5, paths=["p"])
        self.assertTrue(rpc.connect())
        stream.fail_write = True
        self.assertFalse(rpc.set_activity({"details": "boom"}))
        self.assertFalse(rpc.connected)
        self.assertTrue(stream.closed)
        self.assertFalse(rpc.clear())
        self.assertFalse(rpc.connected)

    def test_broken_pipe_open_returns_none_is_ignored(self):
        rpc = DiscordRPC("42", pipe_open=lambda path: None, paths=["a", "b"])
        self.assertFalse(rpc.connect())

    def test_set_from_status(self):
        stream = _FakeStream(_ready_frame())
        rpc = DiscordRPC("42", pipe_open=lambda path: stream, pid=5, paths=["p"])
        self.assertTrue(rpc.connect())
        self.assertTrue(
            rpc.set_from_status(
                {"battery_percent": 66, "session_mode": "desktop"}, "Hades", now=1000, start_ts=900
            )
        )
        frames = _written_frames(stream)
        activity = frames[-1][1]["args"]["activity"]
        self.assertEqual(activity["name"], "Hades")
        self.assertEqual(activity["details"], "DeckDeck — управление Steam Deck")
        self.assertEqual(activity["buttons"][0]["label"], "Установить DeckDeck")
        self.assertIn("66%", activity["state"])
        self.assertIn("Рабочий стол", activity["state"])
        self.assertEqual(activity["timestamps"], {"start": 900})
        # connected=False очищает присутствие
        self.assertTrue(rpc.set_from_status({}, "", connected=False))
        frames = _written_frames(stream)
        self.assertIsNone(frames[-1][1]["args"]["activity"])
        rpc.close()

    def test_background_updater(self):
        stream = _FakeStream(_ready_frame())
        rpc = DiscordRPC("42", pipe_open=lambda path: stream, pid=5, paths=["p"])
        calls: list[int] = []

        def provider():
            calls.append(1)
            return {"details": "bg"} if len(calls) == 1 else None

        thread = rpc.start_background(provider, interval=0.02)
        self.assertIsNotNone(thread)
        deadline = time.time() + 2.0
        while time.time() < deadline:
            frames = _written_frames(stream)
            activities = [f[1]["args"]["activity"] for f in frames if f[0] == OP_FRAME]
            if len(activities) >= 2:
                break
            time.sleep(0.01)
        rpc.stop_background()
        self.assertFalse(thread.is_alive())
        frames = _written_frames(stream)
        activities = [f[1]["args"]["activity"] for f in frames if f[0] == OP_FRAME]
        self.assertGreaterEqual(len(activities), 2)
        self.assertEqual(activities[0], {"details": "bg"})
        self.assertIsNone(activities[1])
        rpc.close()

    def test_background_disabled_client_stops_immediately(self):
        calls: list[int] = []
        rpc = DiscordRPC("", pipe_open=lambda path: _FakeStream(_ready_frame()))
        thread = rpc.start_background(lambda: calls.append(1) or {"details": "x"}, interval=0.02)
        thread.join(timeout=1.0)
        self.assertFalse(thread.is_alive())
        self.assertEqual(calls, [])
        rpc.stop_background()


class DiscordSettingsTests(unittest.TestCase):
    def test_builtin_client_id_and_override(self):
        self.assertEqual(dr.DEFAULT_CLIENT_ID, "1588022426766282754")
        self.assertTrue(dr.DEFAULT_CLIENT_ID.isdigit())
        self.assertEqual(client_id_from_settings(None), dr.DEFAULT_CLIENT_ID)
        self.assertEqual(client_id_from_settings(_MemStore()), dr.DEFAULT_CLIENT_ID)
        self.assertEqual(client_id_from_settings(_MemStore({dr.CLIENT_ID_SETTING_KEY: "  "})), dr.DEFAULT_CLIENT_ID)
        self.assertEqual(client_id_from_settings(_MemStore({dr.CLIENT_ID_SETTING_KEY: " 42 "})), "42")

        class Broken:
            def get(self, key, default=None):
                raise RuntimeError("boom")

        self.assertEqual(client_id_from_settings(Broken()), dr.DEFAULT_CLIENT_ID)
        rpc = DiscordRPC()
        self.assertTrue(rpc.enabled)
        self.assertEqual(rpc.client_id, dr.DEFAULT_CLIENT_ID)

    def test_enabled_default_and_values(self):
        self.assertFalse(rpc_enabled(None))
        # По умолчанию (ключ не задан) Rich Presence включён
        self.assertTrue(rpc_enabled(_MemStore()))
        self.assertTrue(rpc_enabled(_MemStore({dr.SETTINGS_KEY: None})))
        self.assertFalse(rpc_enabled(_MemStore({dr.SETTINGS_KEY: False})))
        self.assertFalse(rpc_enabled(_MemStore({dr.SETTINGS_KEY: "off"})))
        for good in (True, 1, "1", "true", "TRUE", "yes", "on", "да"):
            self.assertTrue(rpc_enabled(_MemStore({dr.SETTINGS_KEY: good})), good)

        class Broken:
            def get(self, key, default=None):
                raise RuntimeError("boom")

            def set(self, key, value):
                raise RuntimeError("boom")

        self.assertFalse(rpc_enabled(Broken()))
        set_rpc_enabled(Broken(), True)  # не выбрасывает
        set_rpc_enabled(None, True)

    def test_set_enabled_and_store_persistence(self):
        mem = _MemStore()
        set_rpc_enabled(mem, True)
        self.assertTrue(rpc_enabled(mem))
        set_rpc_enabled(mem, False)
        self.assertFalse(rpc_enabled(mem))
        with tempfile.TemporaryDirectory() as tmp:
            store = SettingsStore(os.path.join(tmp, "settings.json"))
            # по умолчанию включено, пока пользователь явно не выключил
            self.assertTrue(rpc_enabled(store))
            set_rpc_enabled(store, False)
            self.assertFalse(rpc_enabled(store))
            self.assertIs(store.get(dr.SETTINGS_KEY), False)
            self.assertFalse(rpc_enabled(SettingsStore(store.path)))
            set_rpc_enabled(store, True)
            self.assertTrue(rpc_enabled(SettingsStore(store.path)))


if __name__ == "__main__":
    unittest.main()
