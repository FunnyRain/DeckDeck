"""Минимальный клиент Discord Rich Presence (только стандартная библиотека).

Протокол Discord IPC: локальный named pipe ``\\\\.\\pipe\\discord-ipc-0..9``,
кадр = 4 байта opcode (little-endian uint32) + 4 байта длины JSON (LE) + JSON
в UTF-8. Opcodes: 0 — handshake, 1 — frame (команды/события), 2 — close,
3 — ping, 4 — pong.

Публичный API:
    ``DiscordRPC(client_id, pipe_open=open)`` — клиент:
    ``connect()``, ``set_activity(activity)``, ``clear()``, ``close()``,
    ``set_from_status(status, game_name, connected=True)``; методы никогда не
    выбрасывают исключений при ошибках pipe/сети (просто возвращают ``False``).
    ``build_activity(status, game_name="")`` — чистая сборка activity.
    ``pack_frame`` / ``unpack_frame`` / ``read_frame`` — кадры протокола.
    ``rpc_enabled(store)`` / ``set_rpc_enabled(store, enabled)`` — настройка
    ``discord_rpc_enabled`` в SettingsStore (по умолчанию выключено).

``DEFAULT_CLIENT_ID`` — Application ID приложения DeckDeck в Discord
(1588022426766282754): с ним Rich Presence работает «из коробки» и включён по
умолчанию (настройка ``discord_rpc_enabled``; явное ``false`` выключает).
Пользователь может переопределить ID своим приложением в настройке
``discord_rpc_client_id`` (см. :func:`client_id_from_settings`). Если
``client_id`` пуст, клиент выключен: ``connect()`` сразу возвращает ``False`` и
не открывает pipe.

Activity уходит с ``type: 0`` (Playing) и ``name`` = название запущенной игры
(или «Steam Deck», если игра не запущена), поэтому Discord показывает сверху
«Играет в <игра>» / «Играет в Steam Deck». Вторая строка — «другая информация»
(батарея и режим Deck), внизу — кнопка «Установить DeckDeck» со ссылкой на
последний релиз.
"""

from __future__ import annotations

import json
import os
import struct
import threading
import time
import uuid
from typing import Any, Callable, Optional

__all__ = [
    "SETTINGS_KEY",
    "CLIENT_ID_SETTING_KEY",
    "DEFAULT_CLIENT_ID",
    "DEFAULT_ACTIVITY_NAME",
    "ACTIVITY_BUTTON_LABEL",
    "ACTIVITY_BUTTON_URL",
    "PIPE_PREFIX",
    "PIPE_COUNT",
    "MAX_FRAME_BYTES",
    "OP_HANDSHAKE",
    "OP_FRAME",
    "OP_CLOSE",
    "OP_PING",
    "OP_PONG",
    "DiscordRPCError",
    "DiscordRPC",
    "pack_frame",
    "unpack_frame",
    "read_frame",
    "pipe_paths",
    "build_handshake",
    "build_activity",
    "build_activity_payload",
    "rpc_enabled",
    "set_rpc_enabled",
    "client_id_from_settings",
]

#: Ключ настройки в SettingsStore (включён ли Rich Presence).
SETTINGS_KEY = "discord_rpc_enabled"
#: Псевдоним с явным именем.
DISCORD_RPC_ENABLED_KEY = SETTINGS_KEY
#: Ключ настройки с пользовательским Application ID (переопределяет DEFAULT_CLIENT_ID).
CLIENT_ID_SETTING_KEY = "discord_rpc_client_id"

#: Application ID приложения DeckDeck в Discord Developer Portal.
#: С ним Rich Presence работает без дополнительной настройки; пустая строка — выключено.
DEFAULT_CLIENT_ID = "1588022426766282754"

PIPE_PREFIX = r"\\.\pipe\discord-ipc-"
PIPE_COUNT = 10

MAX_FRAME_BYTES = 1024 * 1024  # разумный предел на кадр (1 МиБ)

OP_HANDSHAKE = 0
OP_FRAME = 1
OP_CLOSE = 2
OP_PING = 3
OP_PONG = 4

_ACTIVITY_TEXT_LIMIT = 128
_DETAILS_DEFAULT = "DeckDeck — управление Steam Deck"
#: Имя активности, когда игра на Deck не запущена: «Играет в Steam Deck».
DEFAULT_ACTIVITY_NAME = "Steam Deck"
#: Кнопка в карточке Rich Presence (Discord поддерживает до двух кнопок-ссылок).
ACTIVITY_BUTTON_LABEL = "Установить DeckDeck"
ACTIVITY_BUTTON_URL = "https://github.com/FunnyRain/DeckDeck/releases/latest"


class DiscordRPCError(Exception):
    """Ошибка протокола/кадра Discord IPC (внутри клиента не всплывает)."""


# ---------------------------------------------------------------------------
# Кадры протокола (чистые функции)
# ---------------------------------------------------------------------------


def pack_frame(op: int, payload: dict) -> bytes:
    """Упаковать кадр: ``<II`` (op, длина) + JSON UTF-8.

    Raises:
        ValueError: если op некорректен, payload не словарь или кадр слишком велик.
    """
    if isinstance(op, bool):
        raise ValueError("op должен быть целым числом")
    try:
        op_int = int(op)
    except (TypeError, ValueError) as exc:
        raise ValueError("op должен быть целым числом") from exc
    if not 0 <= op_int <= 0xFFFFFFFF:
        raise ValueError("op вне диапазона uint32")
    if not isinstance(payload, dict):
        raise ValueError("payload должен быть словарём")
    try:
        body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise ValueError(f"payload не сериализуется в JSON: {exc}") from exc
    if len(body) > MAX_FRAME_BYTES:
        raise ValueError("кадр слишком большой")
    return struct.pack("<II", op_int, len(body)) + body


def _decode_body(body: bytes) -> dict:
    try:
        data = json.loads(body.decode("utf-8"))
    except Exception as exc:  # noqa: BLE001
        raise DiscordRPCError(f"некорректный JSON кадра: {exc}") from exc
    if not isinstance(data, dict):
        raise DiscordRPCError("JSON кадра должен быть объектом")
    return data


def unpack_frame(data: bytes) -> tuple[int, dict]:
    """Распаковать один полный кадр ``data`` → ``(op, payload)``.

    Raises:
        DiscordRPCError: при нехватке байтов, лишних байтах, превышении лимита
            или некорректном JSON/типе payload.
    """
    if not isinstance(data, (bytes, bytearray, memoryview)):
        raise DiscordRPCError("кадр должен быть bytes")
    raw = bytes(data)
    if len(raw) < 8:
        raise DiscordRPCError("слишком короткий заголовок кадра")
    op, length = struct.unpack_from("<II", raw, 0)
    if length > MAX_FRAME_BYTES:
        raise DiscordRPCError("кадр превышает допустимый размер")
    if len(raw) < 8 + length:
        raise DiscordRPCError("кадр обрезан")
    if len(raw) > 8 + length:
        raise DiscordRPCError("лишние байты после кадра")
    return int(op), _decode_body(raw[8:8 + length])


def _read_exact(stream: Any, count: int) -> bytes:
    """Прочитать ровно ``count`` байт из бинарного потока."""
    chunks: list[bytes] = []
    remaining = int(count)
    while remaining > 0:
        chunk = stream.read(remaining)
        if not chunk:
            raise DiscordRPCError("поток закрыт до конца кадра")
        chunks.append(bytes(chunk))
        remaining -= len(chunk)
    return b"".join(chunks)


def read_frame(stream: Any) -> tuple[int, dict]:
    """Прочитать один кадр из бинарного потока (``read(n)``) → ``(op, payload)``."""
    header = _read_exact(stream, 8)
    op, length = struct.unpack("<II", header)
    if length > MAX_FRAME_BYTES:
        raise DiscordRPCError("кадр превышает допустимый размер")
    body = _read_exact(stream, length) if length else b""
    return int(op), _decode_body(body)


def pipe_paths() -> list[str]:
    """Кандидаты путей named pipe Discord: ``discord-ipc-0`` … ``discord-ipc-9``."""
    return [f"{PIPE_PREFIX}{index}" for index in range(PIPE_COUNT)]


def build_handshake(client_id: str) -> dict:
    """Тело handshake-кадра (op 0): ``{"v": 1, "client_id": "..."}``."""
    return {"v": 1, "client_id": str(client_id or "").strip()}


# ---------------------------------------------------------------------------
# Activity
# ---------------------------------------------------------------------------


def _clip(text: Any, limit: int = _ACTIVITY_TEXT_LIMIT) -> str:
    clean = " ".join(str(text or "").split())
    if len(clean) <= limit:
        return clean
    return clean[: max(1, limit - 1)].rstrip() + "…"


def _battery_percent(value: Any) -> Optional[int]:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number or number in (float("inf"), float("-inf")):
        return None
    return max(0, min(100, int(round(number))))


def _mode_label(status: dict) -> str:
    raw = str(status.get("session_mode") or status.get("mode") or "").strip().lower()
    return {"gaming": "Игровой режим", "desktop": "Рабочий стол"}.get(raw, "")


def build_activity(
    status: Any,
    game_name: str = "",
    *,
    connected: Optional[bool] = None,
    now: Optional[float] = None,
    start_ts: Optional[int] = None,
    large_image: str = "deckdeck",
    large_text: str = "DeckDeck",
    name_override: str = "",
    activity_type: int = 0,
    button_label: str = ACTIVITY_BUTTON_LABEL,
    button_url: str = ACTIVITY_BUTTON_URL,
) -> dict:
    """Собрать activity для SET_ACTIVITY из статуса Deck (чистая функция).

    ``name`` — название активности: ``name_override`` → название запущенной игры
    → «Steam Deck». С типом 0 (Playing) Discord показывает сверху
    «Играет в <name>» (например, «Играет в Mixtape» или «Играет в Steam Deck»).
    ``details`` — «DeckDeck — управление Steam Deck» (другая информация).
    ``state`` — батарея/режим Steam Deck (или «Steam Deck не подключён»).
    ``timestamps.start`` — ``start_ts`` либо ``now`` (по умолчанию текущее время).
    ``buttons`` — кнопка «Установить DeckDeck» со ссылкой на последний релиз.
    ``type`` — тип активности Discord (0 — Playing, 2 — Listening, 3 — Watching,
    5 — Competing).
    """
    st = dict(status) if isinstance(status, dict) else {}
    if connected is None:
        connected = bool(st.get("connected", True))
    connected = bool(connected)

    game = _clip(game_name, _ACTIVITY_TEXT_LIMIT)
    details = _DETAILS_DEFAULT
    if not connected:
        state = "Steam Deck не подключён"
    else:
        parts: list[str] = []
        pct = _battery_percent(st.get("battery_percent"))
        if pct is not None:
            battery = f"Батарея {pct}%"
            if str(st.get("battery_status") or "").strip().lower() == "charging":
                battery += " (заряжается)"
            parts.append(battery)
        mode = _mode_label(st)
        if mode:
            parts.append(mode)
        if not parts:
            host = _clip(st.get("hostname"), 48)
            parts.append(f"Steam Deck{(' · ' + host) if host else ''}")
        state = " · ".join(parts)

    if now is None:
        now = time.time()
    try:
        start_value = int(start_ts) if start_ts is not None else int(float(now))
    except (TypeError, ValueError):
        start_value = int(time.time())
    try:
        a_type = int(activity_type)
    except (TypeError, ValueError):
        a_type = 0
    if a_type not in (0, 2, 3, 5):
        a_type = 0

    # Discord принимает name в SET_ACTIVITY: «Играет в <name>».
    override = (
        _clip(name_override, _ACTIVITY_TEXT_LIMIT)
        or game
        or DEFAULT_ACTIVITY_NAME
    )
    activity: dict[str, Any] = {
        "type": a_type,
        "name": override,
        "details": _clip(details, _ACTIVITY_TEXT_LIMIT),
        "state": _clip(state, _ACTIVITY_TEXT_LIMIT),
        "timestamps": {"start": start_value},
        "assets": {
            "large_image": str(large_image or "deckdeck"),
            "large_text": _clip(large_text or "DeckDeck", _ACTIVITY_TEXT_LIMIT),
        },
        "instance": False,
    }
    label = _clip(button_label, 32)
    url = str(button_url or "").strip()
    if label and (url.startswith("https://") or url.startswith("http://")):
        activity["buttons"] = [{"label": label, "url": url}]
    return activity


def build_activity_payload(
    activity: Optional[dict],
    *,
    pid: Optional[int] = None,
    nonce: Optional[str] = None,
) -> dict:
    """Тело команды ``SET_ACTIVITY`` (``activity=None`` — очистка присутствия)."""
    return {
        "cmd": "SET_ACTIVITY",
        "args": {
            "pid": int(pid if pid is not None else os.getpid()),
            "activity": activity if isinstance(activity, dict) else None,
        },
        "nonce": str(nonce) if nonce else uuid.uuid4().hex,
    }


# ---------------------------------------------------------------------------
# Настройка в SettingsStore
# ---------------------------------------------------------------------------


def rpc_enabled(store: Any) -> bool:
    """Включён ли Discord Rich Presence.

    По умолчанию (ключ не задан) — **включён**: приложение использует встроенный
    Application ID DeckDeck, и статус в Discord работает сразу после запуска.
    Явное ``false`` / ``"off"`` в настройке выключает Rich Presence.
    """
    if store is None:
        return False
    try:
        value = store.get(SETTINGS_KEY, None)
    except Exception:  # noqa: BLE001
        return False
    if value is None:
        return True
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "yes", "on", "да")
    return bool(value)


def set_rpc_enabled(store: Any, enabled: bool) -> None:
    """Сохранить выбор пользователя (включено/выключено)."""
    if store is None:
        return
    try:
        store.set(SETTINGS_KEY, bool(enabled))
    except Exception:  # noqa: BLE001
        pass


def client_id_from_settings(store: Any = None) -> str:
    """Application ID для Rich Presence: пользовательский или :data:`DEFAULT_CLIENT_ID`.

    Если в ``store`` задан непустой ключ :data:`CLIENT_ID_SETTING_KEY`, берётся он;
    иначе — встроенный ID приложения DeckDeck.
    """
    custom = ""
    if store is not None:
        try:
            custom = str(store.get(CLIENT_ID_SETTING_KEY, "") or "").strip()
        except Exception:  # noqa: BLE001
            custom = ""
    return custom or str(DEFAULT_CLIENT_ID or "").strip()


# ---------------------------------------------------------------------------
# Клиент
# ---------------------------------------------------------------------------


def _default_pipe_open(path: str) -> Any:
    """Открыть named pipe как бинарный поток без буферизации."""
    return open(path, "r+b", buffering=0)


def _write_all(stream: Any, data: bytes) -> None:
    view = memoryview(data)
    while len(view):
        written = stream.write(view)
        if written is None:
            return
        if written <= 0:
            raise DiscordRPCError("не удалось записать кадр в поток")
        view = view[written:]


class DiscordRPC:
    """Простой клиент Discord IPC.

    Parameters:
        client_id: ID приложения Discord; пустой → клиент выключен.
        pipe_open: функция открытия pipe ``pipe_open(path) -> бинарный поток``
            (по умолчанию ``open(path, "r+b", buffering=0)``); удобно подменять
            в тестах.
        pid: PID для SET_ACTIVITY (по умолчанию текущий процесс).
        paths: список путей pipe (по умолчанию :func:`pipe_paths`).
    """

    def __init__(
        self,
        client_id: str = DEFAULT_CLIENT_ID,
        *,
        pipe_open: Optional[Callable[[str], Any]] = None,
        pid: Optional[int] = None,
        paths: Optional[list[str]] = None,
    ) -> None:
        self.client_id = str(client_id or "").strip()
        self._pipe_open = pipe_open or _default_pipe_open
        self._pid = int(pid) if pid is not None else os.getpid()
        self._paths = list(paths) if paths is not None else pipe_paths()
        self._stream: Any = None
        self._connected = False
        self._ready_payload: Optional[dict] = None
        self.user: Optional[dict] = None
        self._lock = threading.RLock()
        self._bg_stop: Optional[threading.Event] = None
        self._bg_thread: Optional[threading.Thread] = None

    # -- свойства -----------------------------------------------------------
    @property
    def enabled(self) -> bool:
        """True, если задан ``client_id``."""
        return bool(self.client_id)

    @property
    def connected(self) -> bool:
        return bool(self._connected)

    @property
    def ready_payload(self) -> Optional[dict]:
        """Ответ Discord на handshake (``READY``), если подключение удалось."""
        return self._ready_payload

    # -- низкий уровень -----------------------------------------------------
    @staticmethod
    def _safe_close_stream(stream: Any) -> None:
        if stream is None:
            return
        try:
            stream.close()
        except Exception:  # noqa: BLE001
            pass

    def _disconnect_locked(self) -> None:
        stream = self._stream
        self._stream = None
        self._connected = False
        self._safe_close_stream(stream)

    def _send_frame_locked(self, op: int, payload: dict) -> bool:
        stream = self._stream
        if stream is None or not self._connected:
            return False
        try:
            _write_all(stream, pack_frame(op, payload))
            flush = getattr(stream, "flush", None)
            if callable(flush):
                flush()
            return True
        except Exception:  # noqa: BLE001 - обрыв pipe не должен ронять приложение
            self._disconnect_locked()
            return False

    # -- подключение --------------------------------------------------------
    def connect(self) -> bool:
        """Подключиться к Discord (перебор ``discord-ipc-0..9``) и сделать handshake.

        Возвращает ``True`` только при успешном ответе на handshake. Любые
        ошибки открытия/чтения/записи тихо игнорируются.
        """
        if not self.enabled:
            return False
        with self._lock:
            if self._connected and self._stream is not None:
                return True
            for path in list(self._paths):
                stream: Any = None
                try:
                    stream = self._pipe_open(path)
                    if stream is None:
                        continue
                    _write_all(stream, pack_frame(OP_HANDSHAKE, build_handshake(self.client_id)))
                    flush = getattr(stream, "flush", None)
                    if callable(flush):
                        flush()
                    op, payload = read_frame(stream)
                    if op != OP_FRAME:
                        raise DiscordRPCError("неожиданный opcode ответа handshake")
                    self._stream = stream
                    self._connected = True
                    self._ready_payload = payload
                    data = payload.get("data") if isinstance(payload, dict) else None
                    user = data.get("user") if isinstance(data, dict) else None
                    self.user = user if isinstance(user, dict) else None
                    return True
                except Exception:  # noqa: BLE001
                    self._safe_close_stream(stream)
                    self._stream = None
                    self._connected = False
                    self._ready_payload = None
                    self.user = None
                    continue
            return False

    # -- присутствие --------------------------------------------------------
    def set_activity(self, activity: Optional[dict], *, pid: Optional[int] = None, nonce: Optional[str] = None) -> bool:
        """Отправить ``SET_ACTIVITY`` (при необходимости сначала подключиться).

        ``activity=None`` очищает присутствие. Возвращает ``True`` при успешной
        записи кадра; ошибки не выбрасываются.
        """
        if not self.enabled:
            return False
        with self._lock:
            if not self._connected or self._stream is None:
                if not self.connect():
                    return False
            payload = build_activity_payload(
                activity,
                pid=self._pid if pid is None else pid,
                nonce=nonce,
            )
            return self._send_frame_locked(OP_FRAME, payload)

    def clear(self) -> bool:
        """Очистить Rich Presence (только если уже подключены)."""
        with self._lock:
            if not self._connected or self._stream is None:
                return False
            return self._send_frame_locked(OP_FRAME, build_activity_payload(None, pid=self._pid))

    def set_from_status(
        self,
        status: Any,
        game_name: str = "",
        *,
        connected: bool = True,
        now: Optional[float] = None,
        start_ts: Optional[int] = None,
        large_image: str = "deckdeck",
        large_text: str = "DeckDeck",
        name_override: str = "",
        activity_type: int = 0,
    ) -> bool:
        """Обновить присутствие по статусу Deck и названию игры.

        Если ``connected=False`` — присутствие очищается (когда есть соединение
        с Discord); иначе собирается :func:`build_activity` и отправляется.
        При запущенной игре ``name_override`` = название игры (карточка
        «Играет в <игра>»).
        """
        if not connected:
            return self.clear()
        # connected=None: если в status есть ключ "connected" (связь с Deck),
        # состояние («Steam Deck не подключён») берётся из него; иначе — True.
        activity = build_activity(
            status,
            game_name,
            connected=None,
            now=now,
            start_ts=start_ts,
            large_image=large_image,
            large_text=large_text,
            name_override=name_override,
            activity_type=activity_type,
        )
        return self.set_activity(activity)

    # -- фоновая отправка (необязательно) -----------------------------------
    def start_background(self, provider: Callable[[], Optional[dict]], interval: float = 15.0) -> Optional[threading.Thread]:
        """Запустить фоновый поток, периодически вызывающий ``provider()``.

        ``provider`` возвращает activity-dict (отправляется ``set_activity``)
        или ``None`` (присутствие очищается). Исключения внутри подавляются.
        """
        self.stop_background()
        try:
            period = max(0.02, float(interval))
        except (TypeError, ValueError):
            period = 15.0
        stop = threading.Event()

        def loop() -> None:
            while not stop.is_set():
                try:
                    if not self.enabled:
                        return
                    activity = provider()
                    if activity:
                        self.set_activity(activity)
                    elif self._connected:
                        self.clear()
                except Exception:  # noqa: BLE001
                    pass
                if stop.wait(period):
                    break

        thread = threading.Thread(target=loop, name="deckdeck-discord-rpc", daemon=True)
        self._bg_stop = stop
        self._bg_thread = thread
        thread.start()
        return thread

    def stop_background(self, timeout: float = 2.0) -> None:
        """Остановить фоновый поток (если запущен)."""
        stop = self._bg_stop
        thread = self._bg_thread
        self._bg_stop = None
        self._bg_thread = None
        if stop is not None:
            stop.set()
        if thread is not None and thread is not threading.current_thread():
            try:
                thread.join(timeout=timeout)
            except Exception:  # noqa: BLE001
                pass

    def close(self) -> None:
        """Закрыть соединение: остановить фон, отправить OP_CLOSE, закрыть pipe."""
        self.stop_background()
        with self._lock:
            if self._stream is not None and self._connected:
                try:
                    self._send_frame_locked(OP_CLOSE, {})
                except Exception:  # noqa: BLE001
                    pass
            self._disconnect_locked()
            self._ready_payload = None
            self.user = None

    def __enter__(self) -> "DiscordRPC":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()
