"""FPS-метр Steam Deck (Gaming Mode) и данные сообщества Deck Verified (SPEC_v13 §1.1).

Поток статистики gamescope (Gaming Mode)
----------------------------------------
Gamescope запущен с ``-T /run/user/1000/gamescope-stats/stats.pipe`` и пишет
в FIFO текстовые строки ``fps=<float>`` и ``focus=<appid|steam>`` (примерно
раз в 300 отрисованных кадров):

* :func:`parse_stats_line` — разбор одной строки в :class:`FpsEvent`;
* :func:`stats_pipe_path` — путь к реальному FIFO на Deck (с учётом ``id -u``);
* :class:`FpsSupport` / :func:`check_fps_support` — проверка доступности
  (игровой режим и занят ли ``stats.pipe`` другим читателем — например,
  оверлеем производительности Steam; сам процесс ``mangoapp`` в SteamOS
  запущен всегда и не мешает, пока не читает pipe);
* :func:`is_mangoapp_running` — есть ли другой держатель ``stats.pipe``
  (историческое имя; True при BUSY);
* :func:`run_stats_reader` — блокирующий ридер FIFO через SSH-канал
  (``cat <pipe>``) для фонового потока GUI (остановка по ``stop_event``).

Учёт сессий и история
---------------------
* :class:`FpsSample`, :class:`FpsSession`, :class:`FpsTracker` — накопление
  сэмплов по текущему focus-appid, завершение сессии при смене игры/steam;
* :class:`FpsStore` — локальная история замеров
  (``%APPDATA%\\SteamDeckManager\\fps_history.json``, атомарная запись UTF-8).

Deck Verified (сообщество, без API-ключа)
-----------------------------------------
* :class:`DVReport`, :class:`DVGame`, :func:`parse_target_fps`,
  :func:`deck_verified_reports` — отчёты сообщества об ожидаемом FPS и
  настройках для Steam Deck (API ``deckverified.games``, кэш 12 ч в
  ``%LOCALAPPDATA%\\SteamDeckManager\\cache\\deckverified``);
* :func:`parse_sharedeck_html`, :func:`sharedeck_reports`,
  :func:`community_reports` — fallback-источник ShareDeck (sharedeck.games):
  HTML-фрагмент отчётов, кэш 12 ч и объединение «Deck Verified → ShareDeck».

Реальный Deck/сеть напрямую не используются — только переданный SSH-клиент
и stdlib ``urllib``.
"""

from __future__ import annotations

import html
import json
import math
import os
import re
import shlex
import socket
import tempfile
import threading
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from html.parser import HTMLParser
from typing import Any, Callable, Optional

__all__ = [
    "FpsError",
    "FpsEvent",
    "GAMESCOPE_STATS_PIPE",
    "parse_stats_line",
    "stats_pipe_path",
    "FpsSupport",
    "check_fps_support",
    "run_stats_reader",
    "is_mangoapp_running",
    "FpsSample",
    "FpsSession",
    "FpsTracker",
    "FpsStore",
    "default_fps_store_path",
    "DVReport",
    "DVGame",
    "parse_target_fps",
    "deck_verified_reports",
    "default_deckverified_cache_dir",
    "parse_sharedeck_html",
    "sharedeck_html_matches_appid",
    "sharedeck_reports",
    "community_reports",
    "steamdeckhq_reports",
    "steamfps_reports",
    "resolve_steam_appid_by_name",
    "clear_community_cache",
    "community_reports_all",
]

#: Путь к FIFO статистики gamescope в Gaming Mode (симлинк каталога сессии).
GAMESCOPE_STATS_PIPE = "/run/user/1000/gamescope-stats/stats.pipe"

_DECK_VERIFIED_URL = (
    "https://deckverified.games/deck-verified/api/v1/game_details"
    "?appid={appid}&include_external=true"
)
_USER_AGENT = "DeckDeck/4.1 (Steam Deck Manager)"
_DV_CACHE_TTL = 12 * 60 * 60
_DV_NOTES_MAX_CHARS = 500
_DV_MAX_REPORTS = 10
_SHAREDECK_REPORTS_URL = "https://sharedeck.games/reports"
_SHAREDECK_MAX_REPORTS = 12
_SHAREDECK_NOTES_MAX_CHARS = 400
#: Ссылки с app_id в HTML ShareDeck (вкладки фильтра); глобальная лента их не содержит.
_SHAREDECK_SCOPE_RE = re.compile(r"app_id=(\d+)")
#: Версия схемы кэша ShareDeck (старые записи могли содержать чужие отчёты).
_SHAREDECK_CACHE_SCHEMA = 2
#: Non-Steam ярлыки Steam получают AppID >= 2^31; их нет в Deck Verified/ShareDeck.
_NON_STEAM_MIN_APPID = 2 ** 31

_EXEC_TIMEOUT = 10.0
_SUPPORT_TIMEOUT = 15.0
_READ_CHUNK = 4096
_MAX_LINE_BUFFER = 64 * 1024
_SIGNED_INT_RE = re.compile(r"^[+-]?\d+$")

_FPS_STORE_LIMIT_PER_GAME = 50
_FPS_STORE_LIMIT_TOTAL = 200


# ---------------------------------------------------------------------------
# Исключение
# ---------------------------------------------------------------------------

class FpsError(Exception):
    """Ошибка FPS-метра, истории замеров или Deck Verified API."""


# ---------------------------------------------------------------------------
# A. Поток статистики gamescope
# ---------------------------------------------------------------------------

@dataclass
class FpsEvent:
    """Событие потока статистики gamescope."""

    kind: str            # "fps" | "focus"
    fps: float = 0.0
    focus: str = ""      # "" | "steam" | "<appid>"
    ts: float = 0.0      # time.time() приёма


def _normalize_focus_value(value: Any) -> Optional[str]:
    """Нормализовать значение focus gamescope.

    * ``"steam"`` (без учёта регистра) → ``"steam"``;
    * целое (в т.ч. отрицательное знаковое int32, как отдаёт gamescope для
      Non-Steam ярлыков) → беззнаковый 32-битный appid: ``str(int(v) & 0xFFFFFFFF)``;
    * ``0`` (после маски) — нет активной игры → ``""``;
    * не целое/пустое → ``None`` (мусор).
    """
    text = str(value if value is not None else "").strip()
    if not text:
        return None
    if text.lower() == "steam":
        return "steam"
    if not _SIGNED_INT_RE.match(text):
        return None
    try:
        number = int(text, 10)
    except ValueError:
        return None
    unsigned = number & 0xFFFFFFFF
    if unsigned == 0:
        return ""
    return str(unsigned)


def parse_stats_line(line: str) -> Optional[FpsEvent]:
    """Разобрать строку статистики gamescope в :class:`FpsEvent` (или ``None``).

    Понимает ``fps=<float>`` (в т.ч. десятичную запятую) и
    ``focus=<appid|steam>``; терпимо к ``\\r``, пробелам вокруг ключа/значения
    и BOM. ``focus``-appid приводится к беззнаковому 32-битному целому
    (``focus=-1830303373`` → ``"2464663923"``); ``focus=0`` — нет игры
    (``focus=""``). Пустое/мусор/NaN/inf/отрицательный fps/нецелый focus →
    ``None``. ``ts`` у результата — ``0.0`` (время приёма проставляет ридер).
    """
    if not isinstance(line, str):
        return None
    text = line.replace("\ufeff", "").strip()
    if not text or "=" not in text:
        return None
    key, _, value = text.partition("=")
    key_norm = key.strip().lower()
    val = value.strip()
    if not val:
        return None
    if key_norm == "fps":
        num_text = val
        if "," in num_text and "." not in num_text:
            num_text = num_text.replace(",", ".")
        try:
            fps = float(num_text)
        except (TypeError, ValueError):
            return None
        if not math.isfinite(fps) or fps < 0:
            return None
        return FpsEvent(kind="fps", fps=fps)
    if key_norm == "focus":
        if any(ch.isspace() for ch in val):
            return None
        focus = _normalize_focus_value(val)
        if focus is None:
            return None
        return FpsEvent(kind="focus", focus=focus)
    return None


def _stats_pipe_command() -> str:
    """POSIX-sh команда: печатает путь к FIFO статистики gamescope (или пусто)."""
    return (
        'p="/run/user/$(id -u)/gamescope-stats/stats.pipe"; '
        '[ -p "$p" ] && printf "%s" "$p"; exit 0'
    )


def stats_pipe_path(ssh: Any) -> str:
    """Найти FIFO статистики gamescope на Deck (один ``ssh.exec``).

    Предпочитает ``/run/user/1000/gamescope-stats/stats.pipe``; используется
    ``/run/user/$(id -u)/...`` — терпимо к другому UID пользователя. Если
    FIFO нет или ошибка SSH — ``""``.
    """
    try:
        result = ssh.exec(_stats_pipe_command(), timeout=_EXEC_TIMEOUT)
    except Exception:
        return ""
    stdout = getattr(result, "stdout", "") or ""
    if not isinstance(stdout, str):
        stdout = str(stdout)
    for raw_line in stdout.splitlines():
        candidate = raw_line.strip()
        if candidate.startswith("/") and "\x00" not in candidate:
            return candidate
    return ""


def _pipe_probe_script() -> str:
    """Одна POSIX-sh команда: проверить FIFO статистики и кто его читает.

    Вывод (по строкам): ``NOPIPE`` (FIFO нет) либо ``PIPE=<readlink -f>`` +
    ``BUSY=<pid>:<comm>`` (pipe держит открытым другой процесс) или ``FREE``.

    Проверка занятости идёт по открытым дескрипторам ``/proc/<pid>/fd/*``
    (ссылка на ``.../gamescope-stats/stats.pipe`` или ``.../gamescope.*/stats.pipe``),
    а не по имени процесса: ``mangoapp`` в SteamOS запущен всегда с Gaming
    Mode, но не читает pipe, пока оверлей производительности выключен.

    Важно: один ``ls -l /proc/[0-9]*/fd/*`` + ``grep`` выполняется за ~0.2 с,
    тогда как цикл с ``readlink`` на каждый из ~5000 дескрипторов занимал
    ~18 с и приводил к таймауту проверки (15 с) при запущенной игре.
    """
    return (
        'P="/run/user/$(id -u)/gamescope-stats/stats.pipe"\n'
        'if [ ! -p "$P" ]; then echo "NOPIPE"; exit 0; fi\n'
        'echo "PIPE=$(readlink -f "$P")"\n'
        "line=$(ls -l /proc/[0-9]*/fd/* 2>/dev/null | "
        "grep -E 'gamescope-stats/stats\\.pipe|gamescope\\.[^/]*/stats\\.pipe' | head -n 1)\n"
        'if [ -n "$line" ]; then\n'
        "  pid=$(printf '%s\\n' \"$line\" | sed -n 's#^.* /proc/\\([0-9][0-9]*\\)/fd/.*#\\1#p')\n"
        '  if [ -n "$pid" ]; then\n'
        '    comm=$(cat "/proc/$pid/comm" 2>/dev/null)\n'
        '    busy="$pid:${comm:-unknown}"\n'
        '  else\n'
        '    busy=":unknown"\n'
        '  fi\n'
        '  echo "BUSY=$busy"\n'
        'else\n'
        '  echo "FREE"\n'
        'fi\n'
        'exit 0\n'
    )


def _pipe_busy_state_from_output(stdout: Any) -> tuple[bool, str, str]:
    """Разобрать вывод :func:`_pipe_probe_script` → ``(busy, pipe, holder)``."""
    text = stdout if isinstance(stdout, str) else str(stdout or "")
    nopipe = False
    pipe = ""
    holder = ""
    for raw_line in text.replace("\r", "\n").split("\n"):
        line = raw_line.strip()
        if line == "NOPIPE":
            nopipe = True
        elif line.startswith("PIPE="):
            candidate = line[len("PIPE="):].strip()
            if candidate.startswith("/") and "\x00" not in candidate:
                pipe = candidate
        elif line.startswith("BUSY="):
            candidate = line[len("BUSY="):].strip()
            if candidate:
                holder = candidate
    if nopipe:
        return False, "", ""
    if holder:
        return True, pipe, holder
    return False, pipe, ""


def _holder_comm(holder: str) -> str:
    """``"<pid>:<comm>"`` → человекочитаемое имя процесса (``comm``)."""
    raw = str(holder or "").strip()
    if not raw:
        return "неизвестный процесс"
    if ":" in raw:
        pid, comm = raw.split(":", 1)
        comm = comm.strip()
        if comm:
            return f"{comm} (pid {pid.strip()})" if pid.strip() else comm
        return f"pid {pid.strip()}" if pid.strip() else "неизвестный процесс"
    return raw


def _probe_stats_pipe(ssh: Any) -> tuple[bool, str, str]:
    """Один ``ssh.exec``: ``(busy, pipe, holder)``; ошибки SSH/код → исключение."""
    result = ssh.exec(_pipe_probe_script(), timeout=_SUPPORT_TIMEOUT)
    exit_code = getattr(result, "exit_code", 0)
    if exit_code not in (0, None):
        details = (
            str(getattr(result, "stderr", "") or "").strip()
            or str(getattr(result, "stdout", "") or "").strip()
            or f"код возврата {exit_code}"
        )
        raise FpsError(details[-300:])
    return _pipe_busy_state_from_output(getattr(result, "stdout", "") or "")


def is_mangoapp_running(ssh: Any) -> bool:
    """Есть ли другой держатель ``stats.pipe`` (историческое имя).

    True, если какой-либо процесс держит открытым ``stats.pipe`` (BUSY в
    :func:`_pipe_probe_script`, например оверлей производительности Steam);
    ``NOPIPE``/``FREE``/ошибки SSH → ``False``. Сам запущенный процесс
    ``mangoapp`` без открытого pipe не считается.
    """
    try:
        busy, _pipe, _holder = _probe_stats_pipe(ssh)
    except Exception:
        return False
    return bool(busy)


@dataclass
class FpsSupport:
    """Результат проверки доступности FPS-метра в текущем режиме Deck."""

    ok: bool
    status: str          # "ok" | "no_session" | "mangoapp" | "error"
    pipe: str = ""
    message: str = ""    # человекочитаемое пояснение ("" для ok)


_FPS_MSG_NO_SESSION = (
    "FPS-метр доступен только в игровом режиме (Gaming Mode). "
    "Переключите Steam Deck в Gaming Mode и включите FPS-метр снова."
)
_FPS_MSG_PIPE_BUSY = (
    "Поток статистики gamescope (stats.pipe) уже читает другой процесс — {comm}. "
    "Обычно это оверлей производительности Steam: отключите оверлей "
    "производительности в Steam (Настройки → В игре → Оверлей производительности) "
    "и включите FPS-метр снова."
)


def check_fps_support(ssh: Any) -> FpsSupport:
    """Проверить доступность FPS-метра на Deck (один ``ssh.exec``).

    Скрипт :func:`_pipe_probe_script` проверяет FIFO статистики и открытые
    дескрипторы ``/proc/<pid>/fd/*``:

    * ``NOPIPE`` (FIFO нет — Desktop Mode) → ``no_session``;
    * ``BUSY=<pid>:<comm>`` (pipe уже читает другой процесс, например оверлей
      производительности Steam) → ``status="mangoapp"`` с пояснением;
    * ``FREE`` (pipe есть и свободен) → ``ok`` с путём ``pipe``.

    Ошибки SSH → ``FpsSupport(False, "error", message=...)``.
    """
    try:
        busy, pipe, holder = _probe_stats_pipe(ssh)
    except Exception as exc:
        return FpsSupport(
            ok=False,
            status="error",
            message=f"Не удалось проверить доступность FPS-метра: {exc}",
        )
    if busy:
        return FpsSupport(
            ok=False,
            status="mangoapp",
            pipe=pipe,
            message=_FPS_MSG_PIPE_BUSY.format(comm=_holder_comm(holder)),
        )
    if pipe:
        return FpsSupport(ok=True, status="ok", pipe=pipe, message="")
    return FpsSupport(
        ok=False, status="no_session", pipe="", message=_FPS_MSG_NO_SESSION
    )


# ---------------------------------------------------------------------------
# Ридер FIFO (фоновый поток)
# ---------------------------------------------------------------------------

def _open_stats_channel(ssh: Any, pipe: str, timeout: float = 10.0) -> Any:
    """Открыть exec-канал ``cat <pipe>`` через paramiko-транспорт DeckSSH."""
    transport = None
    require_client = getattr(ssh, "_require_client", None)
    if callable(require_client):
        client = require_client()
        if client is not None:
            get_transport = getattr(client, "get_transport", None)
            if callable(get_transport):
                transport = get_transport()
    if transport is None:
        direct = getattr(ssh, "get_transport", None)
        if callable(direct):
            transport = direct()
    if transport is None:
        raise FpsError("Не удалось открыть SSH-канал для чтения статистики gamescope")
    is_active = getattr(transport, "is_active", None)
    if callable(is_active) and not is_active():
        raise FpsError("Соединение с Steam Deck потеряно при открытии потока статистики")
    try:
        channel = transport.open_session(timeout=timeout)
    except TypeError:
        channel = transport.open_session()
    if channel is None:
        raise FpsError("Не удалось открыть SSH-канал для чтения статистики gamescope")
    try:
        channel.exec_command(f"cat {shlex.quote(pipe)}")
    except Exception:
        try:
            channel.close()
        except Exception:
            pass
        raise
    return channel


def _emit_stats_line(raw_line: bytes, on_event: Callable[[FpsEvent], None]) -> None:
    text = raw_line.decode("utf-8", errors="replace")
    event = parse_stats_line(text)
    if event is None:
        return
    event.ts = time.time()
    on_event(event)


def _consume_stats_bytes(
    buf: bytearray, data: bytes, on_event: Callable[[FpsEvent], None]
) -> None:
    buf.extend(data)
    while True:
        idx = buf.find(b"\n")
        if idx < 0:
            break
        raw_line = bytes(buf[:idx])
        del buf[: idx + 1]
        _emit_stats_line(raw_line, on_event)
    if len(buf) > _MAX_LINE_BUFFER:
        # Защита от неограниченного роста буфера при мусоре без переводов строк.
        buf.clear()


def _drain_stderr(channel: Any, stderr_buf: bytearray, limit: int = 4096) -> None:
    ready = getattr(channel, "recv_stderr_ready", None)
    recv_err = getattr(channel, "recv_stderr", None)
    if not callable(ready) or not callable(recv_err):
        return
    try:
        while ready():
            data = recv_err(_READ_CHUNK)
            if not data:
                break
            if len(stderr_buf) < limit:
                stderr_buf.extend(data[: limit - len(stderr_buf)])
    except Exception:
        pass


def _channel_exit_ready(channel: Any) -> bool:
    fn = getattr(channel, "exit_status_ready", None)
    if callable(fn):
        try:
            return bool(fn())
        except Exception:
            return False
    return False


def run_stats_reader(
    ssh: Any,
    on_event: Callable[[FpsEvent], None],
    stop_event: Any,
    poll_timeout: float = 0.5,
) -> None:
    """Блокирующий ридер FIFO статистики gamescope (для фонового потока GUI).

    Открывает канал ``cat <pipe>`` через paramiko-транспорт, построчно читает
    stdout (``recv`` с таймаутом ``poll_timeout``, буферизация до ``\\n``),
    разбирает строки :func:`parse_stats_line` и вызывает ``on_event`` с
    заполненным ``ts=time.time()``. При установленном ``stop_event``, закрытии
    канала или ошибке канал корректно закрывается; исключения пробрасываются
    вызывающему. Если FIFO нет — :class:`FpsError`.
    """
    pipe = stats_pipe_path(ssh)
    if not pipe:
        raise FpsError(
            "Поток статистики gamescope не найден. "
            "FPS-метр доступен только в игровом режиме (Gaming Mode)."
        )
    if stop_event is not None and stop_event.is_set():
        return

    channel = _open_stats_channel(ssh, pipe)
    buf = bytearray()
    stderr_buf = bytearray()
    stopped = False
    try:
        try:
            poll = max(float(poll_timeout), 0.01)
        except (TypeError, ValueError):
            poll = 0.5
        try:
            channel.settimeout(poll)
        except Exception:
            pass

        while True:
            if stop_event is not None and stop_event.is_set():
                stopped = True
                break
            _drain_stderr(channel, stderr_buf)

            # Сначала вычитываем всё, что уже пришло в буфер канала.
            eof = False
            got_any = False
            recv_ready = getattr(channel, "recv_ready", None)
            if callable(recv_ready):
                while True:
                    if stop_event is not None and stop_event.is_set():
                        stopped = True
                        break
                    try:
                        ready = bool(recv_ready())
                    except Exception:
                        ready = False
                    if not ready:
                        break
                    data = channel.recv(_READ_CHUNK)
                    if not data:
                        eof = True
                        break
                    got_any = True
                    _consume_stats_bytes(buf, data, on_event)
            if stopped:
                break
            if eof:
                break
            if got_any:
                continue
            if bool(getattr(channel, "closed", False)) or _channel_exit_ready(channel):
                break

            # Блокирующее чтение с таймаутом, чтобы проверять stop_event.
            try:
                data = channel.recv(_READ_CHUNK)
            except (socket.timeout, TimeoutError):
                continue
            if not data:
                break
            _consume_stats_bytes(buf, data, on_event)

        # Хвост без завершающего перевода строки (если успел прийти).
        if buf.strip():
            _emit_stats_line(bytes(buf), on_event)
        buf.clear()

        if not stopped:
            _drain_stderr(channel, stderr_buf)
            if _channel_exit_ready(channel):
                try:
                    exit_code = int(channel.recv_exit_status())
                except Exception:
                    exit_code = 0
                if exit_code != 0:
                    details = bytes(stderr_buf).decode(
                        "utf-8", errors="replace"
                    ).strip()
                    message = f"Поток статистики gamescope завершился (код {exit_code})"
                    if details:
                        message += f": {details[-200:]}"
                    raise FpsError(message)
    finally:
        try:
            channel.close()
        except Exception:
            pass


# ---------------------------------------------------------------------------
# B. Учёт сессий (чистая логика)
# ---------------------------------------------------------------------------

@dataclass
class FpsSample:
    """Один замер FPS, привязанный к focus (``"steam"`` | ``""`` | appid)."""

    ts: float
    fps: float
    focus: str


@dataclass
class FpsSession:
    """Сессия игры с накопленными FPS-сэмплами."""

    appid: str
    game_name: str = ""
    started_at: float = 0.0
    ended_at: float = 0.0
    samples: int = 0
    avg_fps: float = 0.0
    min_fps: float = 0.0
    max_fps: float = 0.0
    preset: str = ""


class FpsTracker:
    """Копит fps-сэмплы по текущему focus-appid; при смене фокуса/остановке отдаёт сессию.

    ``preset_getter(appid)`` (если задан) вызывается при завершении сессии
    для заполнения :attr:`FpsSession.preset`; исключения геттера игнорируются.
    """

    def __init__(self, preset_getter: Optional[Callable[[str], str]] = None) -> None:
        self._preset_getter = preset_getter
        self._appid: Optional[str] = None
        self._started_at: float = 0.0
        self._last_ts: float = 0.0
        self._samples: int = 0
        self._sum_fps: float = 0.0
        self._min_fps: float = 0.0
        self._max_fps: float = 0.0

    @staticmethod
    def _event_ts(ev: FpsEvent) -> float:
        try:
            ts = float(getattr(ev, "ts", 0.0) or 0.0)
        except (TypeError, ValueError):
            return 0.0
        return ts if math.isfinite(ts) and ts > 0 else 0.0

    def _reset_stats(self) -> None:
        self._started_at = 0.0
        self._last_ts = 0.0
        self._samples = 0
        self._sum_fps = 0.0
        self._min_fps = 0.0
        self._max_fps = 0.0

    def _preset_for(self, appid: str) -> str:
        if self._preset_getter is None:
            return ""
        try:
            value = self._preset_getter(appid)
        except Exception:
            return ""
        if value is None:
            return ""
        return str(value).strip()

    def _close_current(self, ended_ts: Optional[float] = None) -> Optional[FpsSession]:
        appid = self._appid
        if appid in (None, "", "steam") or self._samples <= 0:
            return None
        end = ended_ts if (ended_ts is not None and ended_ts > 0) else self._last_ts
        if end <= 0:
            end = self._started_at
        return FpsSession(
            appid=str(appid),
            started_at=self._started_at,
            ended_at=end,
            samples=self._samples,
            avg_fps=self._sum_fps / self._samples,
            min_fps=self._min_fps,
            max_fps=self._max_fps,
            preset=self._preset_for(str(appid)),
        )

    def add(self, ev: FpsEvent) -> Optional[FpsSession]:
        """Обработать событие; вернуть завершённую сессию (если она была с сэмплами)."""
        if ev is None:
            return None
        kind = str(getattr(ev, "kind", "") or "").strip().lower()
        if kind == "focus":
            raw_focus = str(getattr(ev, "focus", "") or "").strip()
            if not raw_focus:
                focus = ""
            else:
                normalized = _normalize_focus_value(raw_focus)
                if normalized is None:
                    return None
                focus = normalized
            ts = self._event_ts(ev)
            if not focus or focus.lower() == "steam":
                closed = self._close_current(ts)
                self._appid = None
                self._reset_stats()
                return closed
            if self._appid == focus:
                return None
            closed = self._close_current(ts)
            self._appid = focus
            self._reset_stats()
            self._started_at = ts
            return closed
        if kind == "fps":
            if self._appid in (None, "", "steam"):
                return None
            raw_fps = getattr(ev, "fps", None)
            if isinstance(raw_fps, bool) or not isinstance(raw_fps, (int, float)):
                return None
            fps = float(raw_fps)
            if not math.isfinite(fps) or fps < 1.0 or fps > 2000.0:
                return None
            ts = self._event_ts(ev)
            if ts <= 0:
                ts = time.time()
            if self._samples == 0:
                if self._started_at <= 0:
                    self._started_at = ts
                self._min_fps = fps
                self._max_fps = fps
            else:
                if fps < self._min_fps:
                    self._min_fps = fps
                if fps > self._max_fps:
                    self._max_fps = fps
            self._samples += 1
            self._sum_fps += fps
            self._last_ts = ts
            return None
        return None

    def finish(self) -> Optional[FpsSession]:
        """Завершить текущую сессию (например, при выключении монитора)."""
        closed = self._close_current(None)
        self._appid = None
        self._reset_stats()
        return closed

    def current(self) -> Optional[dict]:
        """Текущая сессия для UI (или ``None``, если активной игры/сэмплов нет)."""
        if self._appid in (None, "", "steam") or self._samples <= 0:
            return None
        return {
            "appid": str(self._appid),
            "samples": self._samples,
            "avg_fps": self._sum_fps / self._samples,
            "min_fps": self._min_fps,
            "max_fps": self._max_fps,
            "started_at": self._started_at,
        }


# ---------------------------------------------------------------------------
# C. История замеров (локальный JSON)
# ---------------------------------------------------------------------------

def default_fps_store_path() -> str:
    """Путь по умолчанию: ``%APPDATA%\\SteamDeckManager\\fps_history.json``."""
    appdata = os.environ.get("APPDATA")
    if not appdata:
        appdata = os.path.join(os.path.expanduser("~"), "AppData", "Roaming")
    return os.path.join(appdata, "SteamDeckManager", "fps_history.json")


def _text_value(value: Any) -> str:
    if value is None:
        return ""
    return str(value).strip()


def _to_float(value: Any, default: float = 0.0) -> float:
    if isinstance(value, bool):
        return default
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    return number if math.isfinite(number) else default


def _to_int(value: Any, default: int = 0) -> int:
    if isinstance(value, bool):
        return default
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value) if math.isfinite(value) else default
    text = str(value if value is not None else "").strip()
    if not text:
        return default
    try:
        return int(text)
    except ValueError:
        try:
            number = float(text)
        except ValueError:
            return default
        return int(number) if math.isfinite(number) else default


def _session_record_from_dict(data: Any) -> Optional[dict]:
    """Нормализовать запись сессии из JSON (некорректная → ``None``)."""
    if not isinstance(data, dict):
        return None
    appid = _text_value(data.get("appid"))
    if not appid:
        return None
    return {
        "appid": appid,
        "game_name": _text_value(data.get("game_name")),
        "started_at": _to_float(data.get("started_at"), 0.0),
        "ended_at": _to_float(data.get("ended_at"), 0.0),
        "samples": max(_to_int(data.get("samples"), 0), 0),
        "avg_fps": max(_to_float(data.get("avg_fps"), 0.0), 0.0),
        "min_fps": max(_to_float(data.get("min_fps"), 0.0), 0.0),
        "max_fps": max(_to_float(data.get("max_fps"), 0.0), 0.0),
        "preset": _text_value(data.get("preset")),
    }


def _record_from_session(session: FpsSession) -> dict:
    return {
        "appid": _text_value(getattr(session, "appid", "")),
        "game_name": _text_value(getattr(session, "game_name", "")),
        "started_at": _to_float(getattr(session, "started_at", 0.0), 0.0),
        "ended_at": _to_float(getattr(session, "ended_at", 0.0), 0.0),
        "samples": max(_to_int(getattr(session, "samples", 0), 0), 0),
        "avg_fps": _to_float(getattr(session, "avg_fps", 0.0), 0.0),
        "min_fps": _to_float(getattr(session, "min_fps", 0.0), 0.0),
        "max_fps": _to_float(getattr(session, "max_fps", 0.0), 0.0),
        "preset": _text_value(getattr(session, "preset", "")),
    }


def _weighted_avg_fps(records: list[dict]) -> float:
    if not records:
        return 0.0
    weights = [max(_to_int(r.get("samples"), 0), 0) for r in records]
    total_weight = sum(weights)
    if total_weight > 0:
        value = (
            sum(_to_float(r.get("avg_fps"), 0.0) * w for r, w in zip(records, weights))
            / total_weight
        )
    else:
        value = sum(_to_float(r.get("avg_fps"), 0.0) for r in records) / len(records)
    return round(value, 2)


class FpsStore:
    """Локальная история замеров FPS (JSON-файл, атомарная запись, UTF-8)."""

    FORMAT_VERSION = 1

    def __init__(self, path: Optional[str] = None) -> None:
        if path is None:
            path = default_fps_store_path()
        self.path: str = os.path.abspath(os.fspath(path))
        self._lock = threading.RLock()

    # -- файл ---------------------------------------------------------------

    def _load_unlocked(self) -> list[dict]:
        try:
            if not os.path.isfile(self.path):
                return []
            with open(self.path, "r", encoding="utf-8-sig") as fh:
                raw = json.load(fh)
        except Exception:
            return []
        if isinstance(raw, dict):
            items = raw.get("sessions")
        elif isinstance(raw, list):
            items = raw
        else:
            items = None
        if not isinstance(items, list):
            return []
        records: list[dict] = []
        for item in items:
            record = _session_record_from_dict(item)
            if record is not None:
                records.append(record)
        return records

    def _save_unlocked(self, records: list[dict]) -> None:
        payload = {
            "version": self.FORMAT_VERSION,
            "sessions": records,
        }
        directory = os.path.dirname(self.path) or "."
        os.makedirs(directory, exist_ok=True)
        fd, tmp_path = tempfile.mkstemp(
            prefix="fps_history.", suffix=".tmp", dir=directory
        )
        try:
            try:
                fh = os.fdopen(fd, "w", encoding="utf-8", newline="\n")
            except Exception:
                os.close(fd)
                raise
            with fh:
                json.dump(payload, fh, ensure_ascii=False, indent=2)
                fh.write("\n")
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp_path, self.path)
            tmp_path = ""
        finally:
            if tmp_path:
                try:
                    os.remove(tmp_path)
                except OSError:
                    pass

    @staticmethod
    def _sort_desc(records: list[dict]) -> list[dict]:
        return sorted(
            records,
            key=lambda r: (r["started_at"], r["ended_at"], r["appid"]),
            reverse=True,
        )

    @staticmethod
    def _trim(records: list[dict]) -> list[dict]:
        """Оставить последние 50 сессий на игру и не более 200 всего."""
        kept: list[dict] = []
        per_game: dict[str, int] = {}
        for record in records:
            appid = record["appid"]
            if per_game.get(appid, 0) >= _FPS_STORE_LIMIT_PER_GAME:
                continue
            if len(kept) >= _FPS_STORE_LIMIT_TOTAL:
                continue
            per_game[appid] = per_game.get(appid, 0) + 1
            kept.append(record)
        return kept

    # -- публичный API --------------------------------------------------------

    def add_session(self, session: FpsSession) -> None:
        """Добавить сессию замера; хранить последние 50 на игру / 200 всего."""
        record = _record_from_session(session)
        if not record["appid"]:
            raise ValueError("Некорректная сессия FPS: не указан AppID")
        with self._lock:
            records = self._load_unlocked()
            records.append(record)
            records = self._sort_desc(records)
            records = self._trim(records)
            self._save_unlocked(records)

    def sessions(self, appid: Optional[str] = None) -> list[dict]:
        """Сессии (все или игры ``appid``) по убыванию ``started_at``."""
        with self._lock:
            records = self._load_unlocked()
        if appid is not None:
            target = str(appid).strip()
            records = [r for r in records if r["appid"] == target]
        records = self._sort_desc(records)
        return [dict(r) for r in records]

    def summary(self, appid: str) -> dict:
        """Сводка по игре: сессии, средний/лучший/последний FPS, разрез по пресетам."""
        target = str(appid if appid is not None else "").strip()
        records = self.sessions(target)
        empty = {
            "sessions": 0,
            "avg_fps": 0.0,
            "last_at": 0.0,
            "last_avg": 0.0,
            "best_avg": 0.0,
            "presets": {},
        }
        if not records:
            return empty
        latest = records[0]
        presets: dict[str, list[dict]] = {}
        for record in records:
            preset_id = record.get("preset") or ""
            if preset_id:
                presets.setdefault(preset_id, []).append(record)
        preset_summary = {
            preset_id: {
                "sessions": len(items),
                "avg_fps": _weighted_avg_fps(items),
            }
            for preset_id, items in presets.items()
        }
        return {
            "sessions": len(records),
            "avg_fps": _weighted_avg_fps(records),
            "last_at": _to_float(latest.get("started_at"), 0.0),
            "last_avg": round(_to_float(latest.get("avg_fps"), 0.0), 2),
            "best_avg": round(
                max(_to_float(r.get("avg_fps"), 0.0) for r in records), 2
            ),
            "presets": preset_summary,
        }

    def clear(self, appid: Optional[str] = None) -> int:
        """Удалить историю (всю или только игры ``appid``); вернуть число удалённых."""
        with self._lock:
            records = self._load_unlocked()
            if appid is None:
                kept: list[dict] = []
            else:
                target = str(appid).strip()
                kept = [r for r in records if r["appid"] != target]
            removed = len(records) - len(kept)
            if removed > 0:
                self._save_unlocked(kept)
            return removed


# ---------------------------------------------------------------------------
# D. Deck Verified (сообщество)
# ---------------------------------------------------------------------------

@dataclass
class DVReport:
    """Отчёт сообщества Deck Verified об игре на конкретном устройстве."""

    report_id: int
    title: str
    url: str
    device: str
    target_fps: str
    summary: str = ""
    graphics_settings: str = ""
    display_settings: str = ""
    frame_limit: str = ""
    tdp_limit: str = ""
    performance_rating: str = ""
    battery_life: str = ""
    proton: str = ""
    notes: str = ""
    created_at: str = ""
    updated_at: str = ""
    is_steam_deck: bool = True
    source: str = "deckverified"   # "deckverified" | "sharedeck" | "steamdeckhq" | "steamfps"


@dataclass
class DVGame:
    """Отчёты сообщества для игры (Steam Deck — в ``reports``, прочие — счётчик)."""

    appid: str
    game_name: str = ""
    reports: list[DVReport] = field(default_factory=list)
    other_reports: int = 0
    source: str = "deckverified"   # "deckverified" | "sharedeck" | "mixed"
    #: Источники, отчёты которых вошли в ``reports`` (порядок отображения).
    sources: list[str] = field(default_factory=list)


_FPS_RANGE_RE = re.compile(
    r"^(\d+(?:[.,]\d+)?)\s*(?:-|–|—|−|to)\s*(\d+(?:[.,]\d+)?)\s*(?:fps)?$",
    re.IGNORECASE,
)
_FPS_PLUS_RE = re.compile(r"^(\d+(?:[.,]\d+)?)\s*\+\s*(?:fps)?$", re.IGNORECASE)
_FPS_SINGLE_RE = re.compile(r"^(\d+(?:[.,]\d+)?)\s*(?:fps)?$", re.IGNORECASE)


def _num_token(token: str) -> float:
    return float(token.replace(",", "."))


def parse_target_fps(text: str) -> Optional[tuple[float, float]]:
    """Разобрать целевую частоту кадров из отчёта Deck Verified.

    ``"30-39 FPS"`` → ``(30.0, 39.0)``; ``"40–59 FPS"`` → ``(40.0, 59.0)``;
    ``"60+ FPS"`` → ``(60.0, 0.0)`` (открытый верх: второй элемент ``0.0``);
    ``"60 FPS"`` → ``(60.0, 60.0)``; ``"Unknown"``/мусор/пусто → ``None``.
    """
    if not isinstance(text, str):
        return None
    value = text.replace("\u00a0", " ").replace("\ufeff", "").strip()
    if not value:
        return None
    normalized = re.sub(r"\s+", " ", value)
    match = _FPS_PLUS_RE.match(normalized)
    if match:
        lo = _num_token(match.group(1))
        return (lo, 0.0)
    match = _FPS_RANGE_RE.match(normalized)
    if match:
        lo = _num_token(match.group(1))
        hi = _num_token(match.group(2))
        if lo > hi:
            lo, hi = hi, lo
        return (lo, hi)
    match = _FPS_SINGLE_RE.match(normalized)
    if match:
        val = _num_token(match.group(1))
        return (val, val)
    return None


_MD_IMAGE_RE = re.compile(r"!\[[^\]]*\]\([^)]*\)")
_MD_LINK_RE = re.compile(r"\[([^\]]*)\]\([^)]*\)")
_HTML_IMAGE_RE = re.compile(r"<img\b[^>]*>", re.IGNORECASE)
_MD_HEADING_RE = re.compile(r"(?m)^[ \t]*#{1,6}[ \t]*")
_MD_STAR_BULLET_RE = re.compile(r"(?m)^([ \t]*)\*[ \t]+")
_MD_MULTI_NL_RE = re.compile(r"\n{3,}")
_REPORT_TITLE_RE = re.compile(r'\btitle="([^"]*)"')
_DV_GRAPHICS_MAX_CHARS = 800
_DV_DISPLAY_MAX_CHARS = 300


def _clean_notes(raw: Any, max_chars: int = _DV_NOTES_MAX_CHARS) -> str:
    """Очистить ``additional_notes``: убрать markdown-картинки, ссылки → текст."""
    if raw is None:
        return ""
    text = str(raw)
    if not text.strip():
        return ""
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = _MD_IMAGE_RE.sub("", text)
    text = _HTML_IMAGE_RE.sub("", text)
    text = _MD_LINK_RE.sub(lambda m: (m.group(1) or "").strip(), text)
    lines: list[str] = []
    for raw_line in text.split("\n"):
        line = raw_line.strip()
        if not line:
            if lines and lines[-1] != "":
                lines.append("")
        else:
            lines.append(line)
    while lines and lines[-1] == "":
        lines.pop()
    while lines and lines[0] == "":
        lines.pop(0)
    cleaned = "\n".join(lines).strip()
    if not cleaned:
        return ""
    try:
        limit = int(max_chars)
    except (TypeError, ValueError):
        limit = _DV_NOTES_MAX_CHARS
    if limit <= 0:
        return ""
    if len(cleaned) > limit:
        if limit == 1:
            return "…"
        cleaned = cleaned[: limit - 1].rstrip() + "…"
    return cleaned


def _clean_md(raw: Any, max_chars: int = 0) -> str:
    """Очистить markdown-текст настроек Deck Verified до читаемого plain text.

    * markdown-картинки ``![alt](url)`` и HTML ``<img>`` удаляются;
    * ссылки ``[текст](url)`` → ``текст``;
    * маркеры заголовков ``#{1,6}`` в начале строк убираются;
    * ``**``/``__``/``*``/инлайн-бэктики снимаются (содержимое остаётся),
      ``* item`` превращается в ``- item`` (списки ``- `` сохраняются);
    * лишние пробелы/табы в строках схлопываются, пустые строки в начале/конце
      убираются, 3+ переводов строки схлопываются до 2;
    * при ``max_chars > 0`` текст обрезается с добавлением «…».
    """
    if raw is None:
        return ""
    text = str(raw)
    if not text.strip():
        return ""
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = _MD_IMAGE_RE.sub("", text)
    text = _HTML_IMAGE_RE.sub("", text)
    text = _MD_LINK_RE.sub(lambda m: (m.group(1) or "").strip(), text)
    text = _MD_HEADING_RE.sub("", text)
    text = _MD_STAR_BULLET_RE.sub(r"\1- ", text)
    text = (
        text.replace("**", "")
        .replace("__", "")
        .replace("`", "")
        .replace("*", "")
    )
    lines = [re.sub(r"[ \t]+", " ", raw_line).strip() for raw_line in text.split("\n")]
    cleaned = "\n".join(lines).strip("\n")
    cleaned = _MD_MULTI_NL_RE.sub("\n\n", cleaned).strip()
    if not cleaned:
        return ""
    try:
        limit = int(max_chars) if max_chars else 0
    except (TypeError, ValueError):
        limit = 0
    if limit > 0 and len(cleaned) > limit:
        if limit == 1:
            return "…"
        head = cleaned[: limit - 1]
        # Если обрезка попала внутрь пункта списка — закончить на предыдущей
        # полной строке, чтобы не оставлять висячий «-».
        last_nl = head.rfind("\n")
        tail = head[last_nl + 1:] if last_nl >= 0 else head
        if last_nl > 0 and tail.lstrip().startswith(("- ", "* ")):
            candidate = head[:last_nl].rstrip()
            if candidate:
                head = candidate
        head = head.rstrip()
        if head.endswith(("-", "*", "`", "_", "#")):
            head = head[:-1].rstrip()
        if not head:
            return "…"
        cleaned = head + "…"
    return cleaned


def _clean_report_title(raw_title: Any, summary: str) -> str:
    """Человекочитаемый заголовок отчёта (в API ``title`` — метаданные name=...)."""
    title = _text_value(raw_title)
    match = _REPORT_TITLE_RE.search(title)
    if match:
        candidate = match.group(1).strip()
        if candidate:
            return candidate
    if not title or title.startswith('name="'):
        return summary
    return title


def _limit_text(value: Any) -> str:
    """Числовой лимит/значение из API в строку (``60`` → ``"60"``, ``None`` → ``""``)."""
    if value is None or isinstance(value, bool):
        return ""
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        if not math.isfinite(value):
            return ""
        if value == int(value):
            return str(int(value))
        return str(value)
    return str(value).strip()


def _proton_string(data: dict) -> str:
    tool = _text_value(data.get("steam_play_compatibility_tool_used"))
    version = _text_value(data.get("compatibility_tool_version"))
    if version.lower() in ("default", "none", "null", "n/a"):
        version = ""
    if tool and version:
        return f"{tool} {version}"
    return tool or version


def _parse_dv_report(raw: Any) -> Optional[tuple[DVReport, bool, bool]]:
    """Разобрать один отчёт API → ``(DVReport, is_steam_deck, is_duplicate)``."""
    if not isinstance(raw, dict):
        return None
    data_raw = raw.get("data")
    if not isinstance(data_raw, dict):
        return None
    data = data_raw

    labels: list[str] = []
    raw_labels = raw.get("labels")
    if isinstance(raw_labels, list):
        for item in raw_labels:
            if isinstance(item, dict):
                name = _text_value(item.get("name"))
                if name:
                    labels.append(name)
            elif isinstance(item, str) and item.strip():
                labels.append(item.strip())
    folded = [label.casefold() for label in labels]
    is_duplicate = any("community:duplicate-report" in label for label in folded)

    device = _text_value(data.get("device"))
    device_labels = [label for label in labels if label.casefold().startswith("device:")]
    if device_labels:
        is_deck = any("steam deck" in label.casefold() for label in device_labels)
        if not device:
            device = device_labels[0].split(":", 1)[1].strip()
    elif device:
        is_deck = "steam deck" in device.casefold()
    else:
        is_deck = True

    summary = _text_value(data.get("summary"))
    report = DVReport(
        report_id=_to_int(raw.get("id"), 0),
        title=_clean_report_title(raw.get("title"), summary),
        url=_text_value(raw.get("html_url")),
        device=device,
        target_fps=_text_value(data.get("target_framerate")),
        summary=summary,
        graphics_settings=_clean_md(
            data.get("game_graphics_settings"), _DV_GRAPHICS_MAX_CHARS
        ),
        display_settings=_clean_md(
            data.get("game_display_settings"), _DV_DISPLAY_MAX_CHARS
        ),
        frame_limit=_limit_text(data.get("frame_limit")),
        tdp_limit=_limit_text(data.get("tdp_limit")),
        performance_rating=_text_value(data.get("performance_rating")),
        battery_life=_limit_text(data.get("average_battery_power_draw")),
        proton=_proton_string(data),
        notes=_clean_notes(data.get("additional_notes")),
        created_at=_text_value(raw.get("created_at")),
        updated_at=_text_value(raw.get("updated_at")),
        is_steam_deck=is_deck,
    )
    return report, is_deck, is_duplicate


def _parse_deck_verified_payload(appid: str, payload: Any) -> DVGame:
    """Преобразовать JSON API Deck Verified в :class:`DVGame`."""
    game = DVGame(appid=appid)
    if not isinstance(payload, dict):
        return game
    game_name = _text_value(payload.get("gameName"))
    deck_reports: list[DVReport] = []
    other_reports = 0
    raw_reports = payload.get("reports")
    if isinstance(raw_reports, list):
        for raw in raw_reports:
            if not isinstance(raw, dict):
                continue
            if not game_name:
                data_raw = raw.get("data")
                if isinstance(data_raw, dict):
                    game_name = _text_value(data_raw.get("game_name"))
            parsed = _parse_dv_report(raw)
            if parsed is None:
                continue
            report, is_deck, is_duplicate = parsed
            if is_duplicate:
                continue
            if is_deck:
                deck_reports.append(report)
            else:
                other_reports += 1
    deck_reports.sort(key=lambda r: (r.created_at, r.report_id), reverse=True)
    game.game_name = game_name
    game.reports = deck_reports[:_DV_MAX_REPORTS]
    game.other_reports = other_reports
    return game


def default_deckverified_cache_dir() -> str:
    """Каталог кэша Deck Verified: ``%LOCALAPPDATA%\\SteamDeckManager\\cache\\deckverified``."""
    local = os.environ.get("LOCALAPPDATA")
    if not local:
        local = os.path.join(os.path.expanduser("~"), "AppData", "Local")
    return os.path.join(local, "SteamDeckManager", "cache", "deckverified")


def _normalize_appid(appid: Any) -> str:
    """AppID — только ASCII-цифры (иначе :class:`FpsError`)."""
    if isinstance(appid, bool) or appid is None:
        raise FpsError(f"Некорректный AppID игры: {appid!r} (ожидаются только цифры)")
    text = str(appid).strip()
    if not text or not text.isascii() or not text.isdigit():
        raise FpsError(f"Некорректный AppID игры: {appid!r} (ожидаются только цифры)")
    return text.lstrip("0") or "0"


def _is_shortcut_appid(appid: str) -> bool:
    """True для AppID ярлыка Non-Steam (``>= 2^31``, см. ``shortcuts.vdf``)."""
    text = str(appid or "").strip()
    return text.isdigit() and int(text) >= _NON_STEAM_MIN_APPID


def _read_json_file(path: str) -> Optional[dict]:
    try:
        with open(path, "r", encoding="utf-8-sig") as fh:
            data = json.load(fh)
    except Exception:
        return None
    return data if isinstance(data, dict) else None


def _cache_is_fresh(cache: Optional[dict], ttl: float, now: Optional[float] = None) -> bool:
    if not isinstance(cache, dict):
        return False
    fetched_at = cache.get("fetched_at")
    if isinstance(fetched_at, bool) or not isinstance(fetched_at, (int, float)):
        return False
    saved = float(fetched_at)
    if not math.isfinite(saved) or saved <= 0:
        return False
    current = time.time() if now is None else now
    age = current - saved
    return 0 <= age < ttl


def _game_from_cache(cache: Optional[dict], appid: str) -> Optional[DVGame]:
    if not isinstance(cache, dict) or "payload" not in cache:
        return None
    cached_appid = _text_value(cache.get("appid"))
    if cached_appid and cached_appid != appid:
        return None
    payload = cache.get("payload")
    if payload is not None and not isinstance(payload, dict):
        return None
    return _parse_deck_verified_payload(appid, payload)


def _write_cache_best_effort(path: str, data: dict) -> None:
    directory = os.path.dirname(path) or "."
    tmp_path = ""
    try:
        os.makedirs(directory, exist_ok=True)
        fd, tmp_path = tempfile.mkstemp(
            prefix="deckverified.", suffix=".tmp", dir=directory
        )
        try:
            fh = os.fdopen(fd, "w", encoding="utf-8", newline="\n")
        except Exception:
            os.close(fd)
            raise
        with fh:
            json.dump(data, fh, ensure_ascii=False, separators=(",", ":"))
            fh.write("\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, path)
        tmp_path = ""
    except Exception:
        pass
    finally:
        if tmp_path:
            try:
                os.remove(tmp_path)
            except OSError:
                pass


def _fetch_deck_verified(appid: str, timeout: float) -> Optional[dict]:
    """GET Deck Verified API; ``None`` для 404/204/пустого ответа; ошибки → FpsError."""
    url = _DECK_VERIFIED_URL.format(appid=appid)
    request = urllib.request.Request(
        url,
        headers={
            "User-Agent": _USER_AGENT,
            "Accept": "application/json",
        },
        method="GET",
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            status = getattr(response, "status", 200)
            raw = response.read()
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return None
        raise FpsError(
            f"Ошибка Deck Verified API (HTTP {exc.code}): {exc.reason}"
        ) from exc
    except FpsError:
        raise
    except Exception as exc:
        raise FpsError(f"Не удалось обратиться к Deck Verified API: {exc}") from exc

    if status == 204:
        return None
    if isinstance(raw, (bytes, bytearray)):
        text = bytes(raw).decode("utf-8", errors="replace")
    else:
        text = str(raw or "")
    if not text.strip():
        return None
    try:
        payload = json.loads(text)
    except Exception as exc:
        raise FpsError(f"Deck Verified API вернул некорректный JSON: {exc}") from exc
    if not isinstance(payload, dict):
        raise FpsError("Deck Verified API вернул неожиданный ответ")
    return payload


def deck_verified_reports(
    appid: str,
    *,
    force: bool = False,
    cache_dir: Optional[str] = None,
    timeout: float = 15.0,
) -> DVGame:
    """Отчёты сообщества Deck Verified для игры ``appid`` (кэш 12 ч).

    Запрос: ``GET https://deckverified.games/deck-verified/api/v1/game_details
    ?appid=<appid>&include_external=true`` (обязательный ``User-Agent``, без
    API-ключа). В ``DVGame.reports`` — только отчёты для Steam Deck (без
    дублей с меткой ``community:duplicate-report``), по ``created_at`` убыв.
    (до 10); ``other_reports`` — число отчётов для других устройств (ROG Ally
    и т.п.). Кэш: ``<cache_dir>/<appid>.json`` (по умолчанию
    ``%LOCALAPPDATA%\\SteamDeckManager\\cache\\deckverified``), атомарная
    запись. При ошибке сети возвращается устаревший кэш, если он есть, иначе
    :class:`FpsError`. 404/204/пусто → ``DVGame(appid, reports=[])``.
    """
    app = _normalize_appid(appid)
    if _is_shortcut_appid(app):
        # Ярлыки Non-Steam не индексируются Deck Verified — без сети и кэша.
        return DVGame(appid=app, reports=[])
    directory = (
        os.fspath(cache_dir) if cache_dir else default_deckverified_cache_dir()
    )
    cache_path = os.path.join(directory, f"{app}.json")
    cache = _read_json_file(cache_path)
    cached_game = _game_from_cache(cache, app)
    if not force and cached_game is not None and _cache_is_fresh(cache, _DV_CACHE_TTL):
        return cached_game

    try:
        payload = _fetch_deck_verified(app, timeout)
        game = _parse_deck_verified_payload(app, payload)
    except FpsError as exc:
        if cached_game is not None:
            return cached_game
        raise exc

    _write_cache_best_effort(
        cache_path,
        {"appid": app, "fetched_at": time.time(), "payload": payload},
    )
    return game


# ---------------------------------------------------------------------------
# E. ShareDeck (sharedeck.games) — fallback-источник отчётов сообщества
# ---------------------------------------------------------------------------

_SHAREDECK_REPORT_ID_RE = re.compile(r'''(?<![\w-])id=["']report_(\d+)["']''')

_VOID_TAGS = frozenset(
    {
        "area", "base", "br", "col", "embed", "hr", "img", "input", "link",
        "meta", "param", "source", "track", "wbr", "path", "circle", "rect",
        "line", "polyline", "polygon", "use",
    }
)
_TEXT_BLOCK_TAGS = frozenset(
    {
        "br", "p", "div", "li", "ul", "ol", "tr", "td", "th", "h1", "h2",
        "h3", "h4", "h5", "h6", "blockquote", "pre", "section", "article",
        "figure", "figcaption",
    }
)


def _collapse_ws(value: Any) -> str:
    """Схлопнуть все пробельные последовательности в один пробел и обрезать края."""
    if value is None:
        return ""
    return re.sub(r"\s+", " ", str(value)).strip()


class _MiniNode:
    """Минимальный узел DOM для разбора HTML-фрагмента ShareDeck."""

    __slots__ = ("tag", "attrs", "children", "parent")

    def __init__(self, tag: str, attrs: Any = None, parent: Optional["_MiniNode"] = None) -> None:
        self.tag = tag
        self.attrs = dict(attrs or [])
        self.children: list[Any] = []
        self.parent = parent


class _MiniHTMLParser(HTMLParser):
    """Терпимый HTMLParser, строящий простое дерево ``_MiniNode``."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.root = _MiniNode("root")
        self._stack: list[_MiniNode] = [self.root]

    def handle_starttag(self, tag: str, attrs: Any) -> None:
        name = str(tag or "").lower()
        node = _MiniNode(name, attrs, self._stack[-1])
        self._stack[-1].children.append(node)
        if name not in _VOID_TAGS:
            self._stack.append(node)

    def handle_startendtag(self, tag: str, attrs: Any) -> None:
        node = _MiniNode(str(tag or "").lower(), attrs, self._stack[-1])
        self._stack[-1].children.append(node)

    def handle_endtag(self, tag: str) -> None:
        name = str(tag or "").lower()
        if name in _VOID_TAGS:
            return
        for index in range(len(self._stack) - 1, 0, -1):
            if self._stack[index].tag == name:
                del self._stack[index:]
                break

    def handle_data(self, data: str) -> None:
        if data:
            self._stack[-1].children.append(data)


def _iter_nodes(node: _MiniNode):
    for child in node.children:
        if isinstance(child, _MiniNode):
            yield child
            yield from _iter_nodes(child)


def _node_text(node: Any) -> str:
    """Текст узла (без тегов); блочные теги/``br`` разделяются пробелами."""
    if isinstance(node, str):
        return node
    parts: list[str] = []

    def walk(current: _MiniNode) -> None:
        for child in current.children:
            if isinstance(child, str):
                parts.append(child)
            elif isinstance(child, _MiniNode):
                block = child.tag in _TEXT_BLOCK_TAGS
                if block:
                    parts.append(" ")
                walk(child)
                if block:
                    parts.append(" ")

    if isinstance(node, _MiniNode):
        walk(node)
    return "".join(parts)


def _none_empty(value: Any) -> str:
    """``"none"``/``"n/a"``/пусто → ``""``, иначе схлопнутый текст."""
    text = _collapse_ws(value)
    if text.lower() in ("none", "n/a", "na", "-", "—", "null"):
        return ""
    return text


def _normalize_sharedeck_fps(raw: Any) -> str:
    """``"40fps"`` → ``"40 FPS"``, ``"30-45fps"`` → ``"30-45 FPS"``, пусто → ``""``."""
    text = _collapse_ws(raw)
    if not text:
        return ""
    if text.lower() in ("none", "n/a", "na", "-", "—", "null"):
        return ""
    base = re.sub(r"(?i)\s*fps\s*$", "", text).strip()
    if not base:
        return text
    return f"{base} FPS"


def _normalize_sharedeck_resolution(raw: Any) -> str:
    """``"1280 x 800"`` → ``"1280×800"`` (нормализация разделителя)."""
    text = _collapse_ws(raw)
    if not text:
        return ""
    return re.sub(r"(?<=\d)\s*[xх×]\s*(?=\d)", "×", text, flags=re.IGNORECASE)


def _clean_sharedeck_note(raw: Any, max_chars: int = _SHAREDECK_NOTES_MAX_CHARS) -> str:
    """Текст заметки ShareDeck: без тегов/картинок, одна строка, лимит с «…»."""
    if raw is None:
        return ""
    text = str(raw)
    text = text.replace("\u200b", "").replace("\ufeff", "")
    text = _collapse_ws(text)
    if not text:
        return ""
    try:
        limit = int(max_chars)
    except (TypeError, ValueError):
        limit = _SHAREDECK_NOTES_MAX_CHARS
    if limit <= 0:
        return ""
    if len(text) > limit:
        if limit == 1:
            return "…"
        text = text[: limit - 1].rstrip() + "…"
    return text


def _sharedeck_title(preset: str, target_fps: str) -> str:
    parts: list[str] = []
    if preset:
        parts.append(f"пресет {preset}")
    if target_fps:
        parts.append(f"~{target_fps}")
    if not parts:
        return "ShareDeck"
    return "ShareDeck · " + ", ".join(parts)


def _parse_sharedeck_card(card_html: str, report_id: int, appid: str) -> Optional[DVReport]:
    """Разобрать одну карточку отчёта ShareDeck (фрагмент HTML) в :class:`DVReport`."""
    try:
        parser = _MiniHTMLParser()
        parser.feed(card_html)
        parser.close()
    except Exception:
        return None
    card = parser.root

    device = ""
    badge_found = False
    for node in _iter_nodes(card):
        cls = str(node.attrs.get("class") or "")
        if "rounded-full" not in cls:
            continue
        text = _collapse_ws(_node_text(node)).upper()
        if text == "OLED":
            device = "Valve Steam Deck OLED"
            badge_found = True
            break
        if text == "LCD":
            device = "Valve Steam Deck LCD"
            badge_found = True
            break
    if not device:
        device = "Valve Steam Deck"

    config: dict[str, str] = {}
    for node in _iter_nodes(card):
        if node.tag != "span":
            continue
        cls = str(node.attrs.get("class") or "")
        if "lowercase" not in cls or "text-sm" not in cls:
            continue
        label = _collapse_ws(_node_text(node)).rstrip(":").strip().lower()
        if not label or label in config:
            continue
        parent = node.parent
        if parent is None:
            continue
        siblings = parent.children
        try:
            index = siblings.index(node)
        except ValueError:
            continue
        value = ""
        for sibling in siblings[index + 1:]:
            if isinstance(sibling, _MiniNode):
                value = _collapse_ws(_node_text(sibling))
                break
        config[label] = value

    note_raw = ""
    for node in _iter_nodes(card):
        if node.tag != "span":
            continue
        label = _collapse_ws(_node_text(node)).rstrip(":").strip().lower()
        if label != "note":
            continue
        parent = node.parent
        if parent is None:
            continue
        siblings = parent.children
        try:
            index = siblings.index(node)
        except ValueError:
            continue
        following = [s for s in siblings[index + 1:] if isinstance(s, _MiniNode)]
        target = None
        for sibling in following:
            cls = str(sibling.attrs.get("class") or "")
            if "prose" in cls or "trix-content" in cls:
                target = sibling
                break
        if target is None and following:
            target = following[0]
        if target is not None:
            note_raw = _node_text(target)
        break

    if not config and not note_raw and not badge_found:
        return None

    preset = _collapse_ws(config.get("graphics preset", ""))
    resolution = _normalize_sharedeck_resolution(config.get("resolution", ""))
    graphics_lines: list[str] = []
    if preset:
        graphics_lines.append(f"Пресет: {preset}")
    if resolution:
        graphics_lines.append(f"Разрешение: {resolution}")
    graphics_settings = "\n".join(graphics_lines)

    refresh = _none_empty(config.get("screen refresh rate", ""))
    display_settings = f"Частота экрана: {refresh}" if refresh else ""

    target_fps = _normalize_sharedeck_fps(config.get("average framerate", ""))
    frame_limit = _collapse_ws(config.get("framerate limit", ""))
    tdp_limit = _none_empty(config.get("tdp limit", ""))
    proton_version = _none_empty(config.get("proton version", ""))
    proton = f"Proton {proton_version}" if proton_version else ""
    notes = _clean_sharedeck_note(note_raw, _SHAREDECK_NOTES_MAX_CHARS)

    app_text = str(appid).strip() if appid is not None else ""
    base_url = (
        f"https://sharedeck.games/apps/{app_text}"
        if app_text
        else _SHAREDECK_REPORTS_URL
    )
    return DVReport(
        report_id=int(report_id),
        title=_sharedeck_title(preset, target_fps),
        url=f"{base_url}#report_{report_id}",
        device=device,
        target_fps=target_fps,
        summary="",
        graphics_settings=graphics_settings,
        display_settings=display_settings,
        frame_limit=frame_limit,
        tdp_limit=tdp_limit,
        performance_rating="",
        battery_life="",
        proton=proton,
        notes=notes,
        created_at="",
        updated_at="",
        is_steam_deck=True,
        source="sharedeck",
    )


def parse_sharedeck_html(html: str, appid: str = "") -> list[DVReport]:
    """Чистый парсер HTML-фрагмента ShareDeck (``/reports?app_id=...``).

    Карточки выделяются по ``id="report_<id>"``; для каждой извлекаются
    устройство (бейдж LCD/OLED), пары label/value (Graphics preset, Screen
    refresh rate, Framerate limit, Average framerate, Tdp limit, resolution,
    Proton version), заметка (блок Note) и собирается :class:`DVReport` с
    ``source="sharedeck"``. Возвращает до 12 отчётов в порядке страницы;
    пустой/битый HTML/мусор → ``[]`` (без исключений).
    """
    if not isinstance(html, str) or not html.strip():
        return []
    try:
        matches = list(_SHAREDECK_REPORT_ID_RE.finditer(html))
    except Exception:
        return []
    if not matches:
        return []
    app_text = str(appid).strip() if appid is not None else ""
    reports: list[DVReport] = []
    for index, match in enumerate(matches):
        if len(reports) >= _SHAREDECK_MAX_REPORTS:
            break
        start = match.start()
        end = matches[index + 1].start() if index + 1 < len(matches) else len(html)
        card_html = html[start:end]
        try:
            report_id = int(match.group(1))
        except (TypeError, ValueError):
            continue
        try:
            report = _parse_sharedeck_card(card_html, report_id, app_text)
        except Exception:
            report = None
        if report is not None:
            reports.append(report)
    return reports


def _report_to_cache_dict(report: DVReport) -> dict:
    return {
        "report_id": report.report_id,
        "title": report.title,
        "url": report.url,
        "device": report.device,
        "target_fps": report.target_fps,
        "summary": report.summary,
        "graphics_settings": report.graphics_settings,
        "display_settings": report.display_settings,
        "frame_limit": report.frame_limit,
        "tdp_limit": report.tdp_limit,
        "performance_rating": report.performance_rating,
        "battery_life": report.battery_life,
        "proton": report.proton,
        "notes": report.notes,
        "created_at": report.created_at,
        "updated_at": report.updated_at,
        "is_steam_deck": bool(report.is_steam_deck),
        "source": report.source,
    }


def _report_from_cache_dict(data: Any) -> Optional[DVReport]:
    if not isinstance(data, dict):
        return None
    report_id = _to_int(data.get("report_id"), 0)
    if report_id <= 0:
        return None
    return DVReport(
        report_id=report_id,
        title=_text_value(data.get("title")),
        url=_text_value(data.get("url")),
        device=_text_value(data.get("device")),
        target_fps=_text_value(data.get("target_fps")),
        summary=_text_value(data.get("summary")),
        graphics_settings=_text_value(data.get("graphics_settings")),
        display_settings=_text_value(data.get("display_settings")),
        frame_limit=_text_value(data.get("frame_limit")),
        tdp_limit=_text_value(data.get("tdp_limit")),
        performance_rating=_text_value(data.get("performance_rating")),
        battery_life=_text_value(data.get("battery_life")),
        proton=_text_value(data.get("proton")),
        notes=str(data.get("notes") or ""),
        created_at=_text_value(data.get("created_at")),
        updated_at=_text_value(data.get("updated_at")),
        is_steam_deck=bool(data.get("is_steam_deck", True)),
        source=_text_value(data.get("source")) or "sharedeck",
    )


def sharedeck_html_matches_appid(html: Any, appid: str) -> bool:
    """True, если HTML-фрагмент ShareDeck точно относится к игре ``appid``.

    На неизвестный ``app_id`` ShareDeck отвечает HTTP 200 глобальной лентой
    последних отчётов без ссылок ``app_id=<id>``. Настоящая страница игры
    (даже пустая — «There are no reports available yet.») содержит вкладки
    фильтра ``/reports?app_id=<id>``, поэтому требуем наличие запрошенного id.
    """
    if not isinstance(html, str) or not html:
        return False
    try:
        app = _normalize_appid(appid)
    except FpsError:
        return False
    try:
        ids = {
            match.group(1).lstrip("0") or "0"
            for match in _SHAREDECK_SCOPE_RE.finditer(html)
        }
    except Exception:
        return False
    return app in ids


def _reports_from_cache(
    cache: Optional[dict], appid: str, schema: int
) -> Optional[list[DVReport]]:
    """Прочитать кэш списка отчётов источника (``schema`` защищает от старых форматов)."""
    if not isinstance(cache, dict) or "reports" not in cache:
        return None
    if cache.get("schema") != schema:
        return None
    cached_appid = _text_value(cache.get("appid"))
    if cached_appid and cached_appid != appid:
        return None
    raw_reports = cache.get("reports")
    if not isinstance(raw_reports, list):
        return None
    reports: list[DVReport] = []
    for item in raw_reports:
        report = _report_from_cache_dict(item)
        if report is not None:
            reports.append(report)
    return reports


def _sharedeck_from_cache(cache: Optional[dict], appid: str) -> Optional[list[DVReport]]:
    return _reports_from_cache(cache, appid, _SHAREDECK_CACHE_SCHEMA)


def _write_reports_cache(
    cache_path: str, appid: str, schema: int, reports: list[DVReport]
) -> None:
    _write_cache_best_effort(
        cache_path,
        {
            "schema": schema,
            "appid": appid,
            "fetched_at": time.time(),
            "reports": [_report_to_cache_dict(report) for report in reports],
        },
    )


def _fetch_sharedeck_html(appid: str, timeout: float) -> str:
    """GET ShareDeck ``/reports?app_id=<appid>`` (HTML-фрагмент); ошибки → FpsError."""
    url = f"{_SHAREDECK_REPORTS_URL}?app_id={appid}"
    request = urllib.request.Request(
        url,
        headers={
            "User-Agent": _USER_AGENT,
            "Accept": "text/html",
            "Turbo-Frame": "reports",
        },
        method="GET",
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            status = getattr(response, "status", 200)
            raw = response.read()
    except urllib.error.HTTPError as exc:
        raise FpsError(
            f"Ошибка ShareDeck (HTTP {exc.code}): {exc.reason}"
        ) from exc
    except FpsError:
        raise
    except Exception as exc:
        raise FpsError(f"Не удалось обратиться к ShareDeck: {exc}") from exc
    if status not in (None, 200):
        raise FpsError(f"Ошибка ShareDeck (HTTP {status})")
    if isinstance(raw, (bytes, bytearray)):
        return bytes(raw).decode("utf-8", errors="replace")
    return str(raw or "")


def sharedeck_reports(
    appid: str,
    *,
    force: bool = False,
    cache_dir: Optional[str] = None,
    timeout: float = 20.0,
) -> list[DVReport]:
    """Отчёты сообщества ShareDeck для игры ``appid`` (HTML, кэш 12 ч).

    GET ``https://sharedeck.games/reports?app_id=<appid>`` с ``User-Agent``
    DeckDeck; HTML разбирается :func:`parse_sharedeck_html`. Кэш:
    ``<cache_dir>/sharedeck_<appid>.json`` (по умолчанию
    ``%LOCALAPPDATA%\\SteamDeckManager\\cache\\deckverified``), атомарная
    запись. При ошибке сети/не-200 возвращается устаревший кэш, если он есть,
    иначе :class:`FpsError`. HTML без отчётов → ``[]`` (кэшируется).
    Неограниченный по игре ответ ShareDeck (глобальная лента без
    ``app_id=<appid>``) и ярлыки Non-Steam → ``[]`` без записи в кэш.
    """
    app = _normalize_appid(appid)
    if _is_shortcut_appid(app):
        return []
    directory = (
        os.fspath(cache_dir) if cache_dir else default_deckverified_cache_dir()
    )
    cache_path = os.path.join(directory, f"sharedeck_{app}.json")
    cache = _read_json_file(cache_path)
    cached = _sharedeck_from_cache(cache, app)
    if not force and cached is not None and _cache_is_fresh(cache, _DV_CACHE_TTL):
        return cached

    try:
        html = _fetch_sharedeck_html(app, timeout)
    except FpsError as exc:
        if cached is not None:
            return cached
        raise exc
    if not sharedeck_html_matches_appid(html, app):
        # Чужой/неотфильтрованный ответ (глобальная лента) — не показываем и не кэшируем.
        return cached if cached is not None else []
    reports = parse_sharedeck_html(html, appid=app)

    _write_cache_best_effort(
        cache_path,
        {
            "schema": _SHAREDECK_CACHE_SCHEMA,
            "appid": app,
            "fetched_at": time.time(),
            "reports": [_report_to_cache_dict(report) for report in reports],
        },
    )
    return reports


def community_reports(
    appid: str,
    *,
    force: bool = False,
    cache_dir: Optional[str] = None,
    timeout: float = 15.0,
) -> DVGame:
    """Отчёты сообщества: Deck Verified, а при отсутствии — ShareDeck.

    1. ``dv = deck_verified_reports(appid, force=force, cache_dir=cache_dir,
       timeout=timeout)``; если ``dv.reports`` непуст → вернуть ``dv``
       (``source="deckverified"``).
    2. Иначе ``sharedeck_reports(appid, force=force, cache_dir=cache_dir,
       timeout=max(timeout, 20.0))``; если список непуст → вернуть
       ``DVGame(appid, game_name=dv.game_name, reports=sd,
       other_reports=dv.other_reports, source="sharedeck")``.
    3. Если ShareDeck упал (:class:`FpsError`) или пуст → вернуть исходный
       ``dv`` (пустой, ``source="deckverified"``).
    """
    dv = deck_verified_reports(appid, force=force, cache_dir=cache_dir, timeout=timeout)
    if dv.reports:
        return dv
    app = dv.appid or _normalize_appid(appid)
    try:
        sd = sharedeck_reports(
            app,
            force=force,
            cache_dir=cache_dir,
            timeout=max(timeout, 20.0),
        )
    except FpsError:
        return dv
    if sd:
        return DVGame(
            appid=app,
            game_name=dv.game_name,
            reports=sd,
            other_reports=dv.other_reports,
            source="sharedeck",
        )
    return dv


# ---------------------------------------------------------------------------
# F. Дополнительные источники: SteamDeckHQ, SteamFPS и общий агрегатор
# ---------------------------------------------------------------------------

_SDHQ_API_URL = "https://steamdeckhq.com/wp-json/wp/v2/game-reviews/"
_STEAMFPS_SEARCH_URL = "https://steamfps.com/api/v1/search"
_STEAMFPS_GAME_URL = "https://steamfps.com/api/v1/games/{slug}"
_STEAM_STORE_SEARCH_URL = "https://store.steampowered.com/api/storesearch/"
_STORE_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0 Safari/537.36 DeckDeck/4.4"
)
_SDHQ_CACHE_SCHEMA = 1
_STEAMFPS_CACHE_SCHEMA = 1


def _http_get_json(url: str, timeout: float, user_agent: str = _USER_AGENT) -> Any:
    """GET JSON с ``User-Agent``; сетевые ошибки/не-200/битый JSON → :class:`FpsError`."""
    request = urllib.request.Request(
        url,
        headers={"User-Agent": user_agent, "Accept": "application/json"},
        method="GET",
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            status = getattr(response, "status", 200)
            raw = response.read()
    except urllib.error.HTTPError as exc:
        raise FpsError(f"Ошибка запроса (HTTP {exc.code}): {exc.reason}") from exc
    except FpsError:
        raise
    except Exception as exc:
        raise FpsError(f"Не удалось выполнить запрос: {exc}") from exc
    if status not in (None, 200):
        raise FpsError(f"Ошибка запроса (HTTP {status})")
    if isinstance(raw, (bytes, bytearray)):
        text = bytes(raw).decode("utf-8", errors="replace")
    else:
        text = str(raw or "")
    try:
        return json.loads(text)
    except Exception as exc:
        raise FpsError(f"Некорректный JSON в ответе: {exc}") from exc


def _html_fragment_to_text(raw: Any, max_chars: int = 0) -> str:
    """HTML (описание/настройки SDHQ) → читаемый текст с переводами строк."""
    if raw is None:
        return ""
    text = str(raw)
    if not text.strip():
        return ""
    text = re.sub(r"(?i)<br\s*/?>", "\n", text)
    text = re.sub(r"(?i)</(?:p|div|li|h[1-6]|tr)\s*>", "\n", text)
    text = re.sub(r"(?i)<li[^>]*>", "• ", text)
    text = re.sub(r"<[^>]+>", " ", text)
    text = html.unescape(text)
    lines = [
        re.sub(r"[ \t]+", " ", line).strip()
        for line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    ]
    cleaned = "\n".join(line for line in lines if line).strip()
    if max_chars > 0 and len(cleaned) > max_chars:
        cleaned = cleaned[: max(1, max_chars - 1)].rstrip() + "…"
    return cleaned


def _normalize_game_name(name: Any) -> str:
    raw = re.sub(r"[®™©]", " ", str(name or ""))
    text = unicodedata.normalize("NFKD", raw)
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    text = text.casefold().replace("&", " and ")
    text = re.sub(r"[^0-9a-zа-яё]+", " ", text)
    return " ".join(text.split())


def _num_text(value: Any) -> str:
    if isinstance(value, bool) or value is None:
        return ""
    if isinstance(value, (int, float)):
        if isinstance(value, float) and not math.isfinite(value):
            return ""
        return str(int(value)) if float(value) == int(value) else str(value)
    return str(value).strip()


def resolve_steam_appid_by_name(title: Any, timeout: float = 10.0) -> str:
    """Найти Steam AppID по точному названию через Steam Store Search.

    Нужно для ярлыков Non-Steam (их AppID >= 2^31 не известен сообществам):
    например «Mixtape» → 2582320. Сравнение нормализованное (регистр, ™/®,
    пунктуация); популярные сокращения (NFS/GTA/…) пробуются в раскрытом виде.
    При неоднозначности/ошибке → ``""``.
    """
    query = str(title or "").strip()
    if not query:
        return ""
    variants = [query]
    aliases = {
        "nfs": "Need for Speed",
        "gta": "Grand Theft Auto",
        "re": "Resident Evil",
        "cod": "Call of Duty",
    }
    for abbr, full in aliases.items():
        if re.search(rf"(?<!\w){re.escape(abbr)}(?!\w)", query, re.IGNORECASE):
            expanded = re.sub(
                rf"(?<!\w){re.escape(abbr)}(?!\w)", full, query, flags=re.IGNORECASE
            )
            if expanded not in variants:
                variants.append(expanded)
    for variant in variants:
        url = (
            f"{_STEAM_STORE_SEARCH_URL}?term={urllib.parse.quote(variant)}"
            "&cc=us&l=english"
        )
        try:
            payload = _http_get_json(url, timeout, user_agent=_STORE_USER_AGENT)
        except Exception:
            continue
        if not isinstance(payload, dict):
            continue
        items = payload.get("items")
        if not isinstance(items, list):
            continue
        wanted = _normalize_game_name(variant)
        if not wanted:
            continue
        for item in items:
            if not isinstance(item, dict):
                continue
            if str(item.get("type") or "app").casefold() not in ("app", "game"):
                continue
            raw_id = item.get("id")
            if isinstance(raw_id, bool) or raw_id is None:
                continue
            appid = str(raw_id).strip()
            if not appid.isdigit():
                continue
            if _normalize_game_name(item.get("name")) == wanted:
                return appid
    return ""


def _parse_sdhq_item(item: Any, appid: str) -> list[DVReport]:
    """Разобрать отзыв SteamDeckHQ (WP REST ``game-reviews``) в отчёты Steam Deck."""
    if not isinstance(item, dict):
        return []
    acf = item.get("acf")
    if not isinstance(acf, dict):
        return []
    raw_app = acf.get("steam_app_id")
    if raw_app not in (None, "") and str(raw_app).strip() != appid:
        return []
    link = _text_value(item.get("link"))
    title_raw = item.get("title")
    if isinstance(title_raw, dict):
        review_title = _html_fragment_to_text(title_raw.get("rendered"), 120)
    else:
        review_title = _text_value(title_raw)
    rating_val = _num_text(acf.get("sdhq_rating"))
    rating_text = f"{rating_val}/5" if rating_val and rating_val != "0" else ""
    review_id = _to_int(item.get("id"), 0)
    excerpt_raw = item.get("excerpt")
    if isinstance(excerpt_raw, dict):
        excerpt_raw = excerpt_raw.get("rendered")
    excerpt = _html_fragment_to_text(excerpt_raw, _DV_NOTES_MAX_CHARS)
    date = _text_value(item.get("date"))
    modified = _text_value(item.get("modified"))
    raw_settings = acf.get("steamos_settings")
    entries: list[Any] = []
    if isinstance(raw_settings, dict):
        entries = [raw_settings]
    elif isinstance(raw_settings, list):
        entries = raw_settings
    reports: list[DVReport] = []
    for index, entry in enumerate(entries):
        if not isinstance(entry, dict):
            continue
        setting = entry.get("steamos_setting") if isinstance(entry.get("steamos_setting"), dict) else entry
        if not isinstance(setting, dict):
            continue
        device = _text_value(setting.get("device"))
        if device and "steam deck" not in device.casefold():
            continue
        device_name = device or "Valve Steam Deck"
        if device_name.casefold() == "steam deck":
            device_name = "Valve Steam Deck"
        refresh_n = _to_int(setting.get("fps_refresh_rate"), 0)
        refresh_text = f"{refresh_n} Гц" if refresh_n > 0 else ""
        cap_raw = _text_value(setting.get("fps_cap"))
        cap_low = cap_raw.casefold()
        target_fps = ""
        frame_limit = ""
        if cap_low not in (
            "", "n/a", "na", "none", "no", "off", "disabled", "-", "—", "no limit", "unlimited",
        ):
            match = re.search(r"\d+(?:[.,]\d+)?", cap_raw)
            if match:
                num = match.group(0).replace(",", ".")
                frame_limit = num
                target_fps = f"{num} FPS"
            else:
                frame_limit = cap_raw
                target_fps = cap_raw
        elif refresh_text:
            target_fps = f"{refresh_n} Hz"
        display_parts: list[str] = []
        if refresh_text:
            display_parts.append(f"Экран: {refresh_text}")
        scaling = _text_value(setting.get("scaling_filter"))
        if scaling and scaling.casefold() not in ("n/a", "none", "default", "-", "—"):
            display_parts.append(f"Масштаб: {scaling}")
        gpu = _text_value(setting.get("gpu_clock_frequency"))
        if gpu and gpu.casefold() not in ("disabled", "n/a", "none", "off", "-", "—"):
            display_parts.append(f"GPU: {gpu}")
        tdp_raw = _text_value(setting.get("tdp_limit"))
        tdp = ""
        if tdp_raw.casefold() not in ("", "n/a", "na", "none", "no", "off", "disabled", "-", "—"):
            if re.fullmatch(r"\d+(?:[.,]\d+)?", tdp_raw):
                tdp = f"{tdp_raw.replace(',', '.')} Вт"
            else:
                tdp = tdp_raw
        proton_raw = _text_value(setting.get("proton_version"))
        proton = ""
        if proton_raw.casefold() not in (
            "", "n/a", "na", "none", "no", "off", "default", "no forced compatibility",
        ):
            proton = proton_raw
        battery = ""
        proj = setting.get("projected_battery_usage_and_temperature")
        if isinstance(proj, dict):
            battery = " · ".join(
                part
                for part in (
                    _text_value(proj.get("gameplay_time")),
                    _text_value(proj.get("wattage")),
                    _text_value(proj.get("temperatures")),
                )
                if part
            )
        graphics = _html_fragment_to_text(setting.get("game_settings"), _DV_GRAPHICS_MAX_CHARS)
        if graphics.casefold() == "no changes needed!":
            graphics = "Изменения не нужны"
        notes_parts: list[str] = []
        if excerpt:
            notes_parts.append(excerpt)
        cats = acf.get("sdhq_rating_categories")
        if isinstance(cats, dict):
            cat_txt = []
            for key, label in (
                ("performance", "произв."),
                ("visuals", "графика"),
                ("stability", "стабильность"),
                ("controls", "управление"),
                ("battery", "батарея"),
            ):
                value = _num_text(cats.get(key))
                if value and value != "0":
                    cat_txt.append(f"{label} {value}/5")
            if cat_txt:
                notes_parts.append("Оценки SDHQ: " + ", ".join(cat_txt))
        report_id = (review_id * 100 + index + 1) if review_id > 0 else (index + 1)
        title = "SteamDeckHQ"
        if review_title:
            title += f" · {review_title}"
        reports.append(
            DVReport(
                report_id=report_id,
                title=title,
                url=link,
                device=device_name,
                target_fps=target_fps,
                summary="",
                graphics_settings=graphics,
                display_settings=" · ".join(display_parts),
                frame_limit=frame_limit,
                tdp_limit=tdp,
                performance_rating=rating_text,
                battery_life=battery,
                proton=proton,
                notes="\n".join(notes_parts),
                created_at=date,
                updated_at=modified,
                is_steam_deck=True,
                source="steamdeckhq",
            )
        )
    return reports


def steamdeckhq_reports(
    appid: str,
    *,
    force: bool = False,
    cache_dir: Optional[str] = None,
    timeout: float = 15.0,
) -> list[DVReport]:
    """Обзор/рекомендованные настройки SteamDeckHQ для Steam-игры ``appid``.

    Публичный WP REST ``/wp-json/wp/v2/game-reviews/?meta_key=steam_app_id``.
    Кэш 12 ч: ``<cache_dir>/sdhq_<appid>.json``. Ярлыки Non-Steam → ``[]``.
    """
    app = _normalize_appid(appid)
    if _is_shortcut_appid(app):
        return []
    directory = os.fspath(cache_dir) if cache_dir else default_deckverified_cache_dir()
    cache_path = os.path.join(directory, f"sdhq_{app}.json")
    cache = _read_json_file(cache_path)
    cached = _reports_from_cache(cache, app, _SDHQ_CACHE_SCHEMA)
    if not force and cached is not None and _cache_is_fresh(cache, _DV_CACHE_TTL):
        return cached
    url = f"{_SDHQ_API_URL}?meta_key=steam_app_id&meta_value={app}"
    try:
        items = _http_get_json(url, timeout)
    except FpsError as exc:
        if cached is not None:
            return cached
        raise exc
    reports: list[DVReport] = []
    if isinstance(items, list):
        for item in items:
            reports.extend(_parse_sdhq_item(item, app))
    _write_reports_cache(cache_path, app, _SDHQ_CACHE_SCHEMA, reports)
    return reports


def _parse_steamfps_game(data: Any, appid: str, slug: str) -> list[DVReport]:
    """Разобрать ответ SteamFPS ``/api/v1/games/<slug>`` в один сводный отчёт."""
    if not isinstance(data, dict):
        return []
    raw_app = data.get("appid")
    if raw_app is not None and str(raw_app).strip() != appid:
        return []
    if not slug:
        slug = _text_value(data.get("slug"))
    sd = data.get("steamDeck")
    if not isinstance(sd, dict):
        return []
    target = _text_value(sd.get("targetFps"))
    fps_num: Optional[float] = None
    fps_raw = sd.get("fps")
    if fps_raw is not None and not isinstance(fps_raw, bool):
        try:
            value = float(fps_raw)
            if math.isfinite(value) and value > 0:
                fps_num = int(value) if value == int(value) else value
        except (TypeError, ValueError):
            fps_num = None
    bands: list[tuple[str, int]] = []
    raw_targets = sd.get("targetReports")
    if isinstance(raw_targets, list):
        for band_item in raw_targets:
            if not isinstance(band_item, dict):
                continue
            band = _text_value(band_item.get("band"))
            count = _to_int(band_item.get("count"), 0)
            if band and count > 0:
                bands.append((band, count))
    if not target and fps_num is None and not bands:
        return []
    if not target:
        if fps_num is not None:
            target = f"{fps_num} FPS"
        elif bands:
            target = sorted(bands, key=lambda b: b[1], reverse=True)[0][0]
    category = _text_value(sd.get("category"))
    resolution = _text_value(sd.get("resolution"))
    provenance_raw = _text_value(sd.get("provenance"))
    provenance_map = {
        "community": "сообщество",
        "measured": "измерено",
        "estimated": "оценка",
    }
    provenance = provenance_map.get(provenance_raw.casefold(), provenance_raw)
    parts: list[str] = []
    deck_parts = [p for p in (category, resolution, provenance) if p]
    if deck_parts:
        parts.append("Deck: " + " · ".join(deck_parts))
    if fps_num is not None:
        parts.append(f"FPS: {fps_num}")
    if bands:
        parts.append("цели: " + ", ".join(f"{band} ×{count}" for band, count in bands))
    elif target:
        parts.append(f"цель: {target}")
    game_title = _text_value(data.get("title"))
    notes = "SteamFPS (CC BY 4.0)" + (f" · {game_title}" if game_title else "")
    return [
        DVReport(
            report_id=1,
            title=f"SteamFPS · {target}" if target else "SteamFPS",
            url=f"https://steamfps.com/games/{slug}" if slug else "https://steamfps.com",
            device="Valve Steam Deck",
            target_fps=target,
            summary=" · ".join(parts),
            notes=notes,
            source="steamfps",
        )
    ]


def steamfps_reports(
    appid: str,
    *,
    title: str = "",
    force: bool = False,
    cache_dir: Optional[str] = None,
    timeout: float = 15.0,
) -> list[DVReport]:
    """Сводка целевого FPS SteamFPS для игры ``appid`` (поиск по названию → slug).

    Публичный API ``steamfps.com/api/v1`` (данные CC BY 4.0, кэш 12 ч:
    ``<cache_dir>/steamfps_<appid>.json``). Без названия/совпадения → ``[]``.
    """
    app = _normalize_appid(appid)
    if _is_shortcut_appid(app):
        return []
    directory = os.fspath(cache_dir) if cache_dir else default_deckverified_cache_dir()
    cache_path = os.path.join(directory, f"steamfps_{app}.json")
    cache = _read_json_file(cache_path)
    cached = _reports_from_cache(cache, app, _STEAMFPS_CACHE_SCHEMA)
    if not force and cached is not None and _cache_is_fresh(cache, _DV_CACHE_TTL):
        return cached
    query = str(title or "").strip()
    if not query:
        return cached if cached is not None else []
    try:
        search_url = (
            f"{_STEAMFPS_SEARCH_URL}?q={urllib.parse.quote(query)}&limit=10"
        )
        payload = _http_get_json(search_url, timeout)
        games = payload.get("games") if isinstance(payload, dict) else None
        slug = ""
        if isinstance(games, list):
            for game in games:
                if not isinstance(game, dict):
                    continue
                if str(game.get("appid") or "").strip() == app:
                    slug = _text_value(game.get("slug"))
                    break
        reports: list[DVReport] = []
        if slug:
            game_url = _STEAMFPS_GAME_URL.format(slug=urllib.parse.quote(slug))
            data = _http_get_json(game_url, timeout)
            reports = _parse_steamfps_game(data, app, slug)
    except FpsError as exc:
        if cached is not None:
            return cached
        raise exc
    _write_reports_cache(cache_path, app, _STEAMFPS_CACHE_SCHEMA, reports)
    return reports


def clear_community_cache(
    appid: Any, cache_dir: Optional[str] = None
) -> int:
    """Удалить локальный кэш отчётов сообщества для игры ``appid``.

    Чистит ``<appid>.json`` (Deck Verified), ``sharedeck_<appid>.json``,
    ``sdhq_<appid>.json`` и ``steamfps_<appid>.json`` в каталоге кэша.
    Возвращает число удалённых файлов; ошибки игнорируются.
    """
    try:
        app = _normalize_appid(appid)
    except FpsError:
        return 0
    directory = os.fspath(cache_dir) if cache_dir else default_deckverified_cache_dir()
    removed = 0
    for name in (
        f"{app}.json",
        f"sharedeck_{app}.json",
        f"sdhq_{app}.json",
        f"steamfps_{app}.json",
    ):
        path = os.path.join(directory, name)
        try:
            if os.path.isfile(path):
                os.remove(path)
                removed += 1
        except OSError:
            continue
    return removed


def community_reports_all(
    appid: str,
    *,
    title: str = "",
    force: bool = False,
    cache_dir: Optional[str] = None,
    timeout: float = 15.0,
    steam_appid: str = "",
) -> DVGame:
    """Отчёты сообщества сразу из нескольких источников (не fallback, а сумма).

    Опрашиваются Deck Verified, ShareDeck, SteamDeckHQ и SteamFPS; ошибка или
    пустота одного источника не мешает остальным. Для ярлыка Non-Steam
    (AppID >= 2^31) AppID ищется по названию в Steam Store (``title``), после
    чего запросы идут по настоящему Steam AppID; если не нашёлся — пустой
    ``DVGame``. В ``DVGame.sources`` — источники, давшие отчёты.
    ``steam_appid`` — ручное сопоставление ярлыка со Steam AppID: если задано
    валидное значение (< 2^31), поиск по названию не выполняется.
    """
    app = _normalize_appid(appid)
    lookup = app
    if _is_shortcut_appid(app):
        manual = ""
        raw_manual = str(steam_appid or "").strip()
        if raw_manual.isascii() and raw_manual.isdigit():
            try:
                manual_num = int(raw_manual)
            except ValueError:
                manual_num = 0
            if 0 < manual_num < _NON_STEAM_MIN_APPID:
                manual = str(manual_num)
        if manual:
            lookup = manual
        else:
            mapped = resolve_steam_appid_by_name(title, timeout=max(timeout, 10.0))
            if not mapped:
                return DVGame(appid=app, game_name=str(title or ""))
            lookup = mapped
    try:
        dv = deck_verified_reports(
            lookup, force=force, cache_dir=cache_dir, timeout=timeout
        )
    except Exception:
        dv = DVGame(appid=lookup)
    try:
        sd = sharedeck_reports(
            lookup, force=force, cache_dir=cache_dir, timeout=max(timeout, 20.0)
        )
    except Exception:
        sd = []
    try:
        sdhq = steamdeckhq_reports(
            lookup, force=force, cache_dir=cache_dir, timeout=timeout
        )
    except Exception:
        sdhq = []
    try:
        sfps = steamfps_reports(
            lookup, title=title, force=force, cache_dir=cache_dir, timeout=timeout
        )
    except Exception:
        sfps = []
    blocks = (
        ("deckverified", list(dv.reports or [])),
        ("sharedeck", list(sd or [])),
        ("steamdeckhq", list(sdhq or [])),
        ("steamfps", list(sfps or [])),
    )
    reports: list[DVReport] = []
    sources: list[str] = []
    for source, items in blocks:
        if items:
            sources.append(source)
            reports.extend(items)
    if len(sources) == 1:
        source_name = sources[0]
    elif sources:
        source_name = "mixed"
    else:
        source_name = "deckverified"
    return DVGame(
        appid=lookup,
        game_name=dv.game_name or str(title or ""),
        reports=reports,
        other_reports=dv.other_reports,
        source=source_name,
        sources=sources,
    )
