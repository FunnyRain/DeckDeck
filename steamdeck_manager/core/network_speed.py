"""Тест скорости интернета и Steam CDN на Steam Deck.

Один SSH-вызов запускает набор лёгких проверок с Deck (никаких загрузок на ПК):

* **Скорость загрузки** через ``curl`` (``-fsSL -o /dev/null -w ... --max-time 15``):
  Cloudflare Speed Test (``speed.cloudflare.com/__down?bytes=10000000``) и
  стабильный файл Steam CDN (``cdn.akamai.steamstatic.com/client/installer/steam.deb``);
* **Ping** (3 пакета) до ``1.1.1.1`` и до ``cdn.akamai.steamstatic.com``;
* **DNS**: разрешение имён ``speed.cloudflare.com`` и ``cdn.akamai.steamstatic.com``
  через ``getent ahosts`` с замером времени.

Модуль содержит чистые построители команд, парсеры и :func:`run_speed_test`.
Результат — :class:`SpeedTestResult` со скоростями в Мбит/с, задержкой в мс и
DNS-данными.
"""

from __future__ import annotations

import math
import re
import shlex
from dataclasses import dataclass, field
from typing import Any, Optional

from .ssh_client import DeckSSHError, DeckSSH

__all__ = [
    "CLOUDFLARE_SPEED_URL",
    "STEAM_CDN_URL",
    "SPEEDTEST_TARGETS",
    "PING_PRIMARY_HOST",
    "PING_STEAM_HOST",
    "PING_HOSTS",
    "DNS_HOSTS",
    "PING_COUNT",
    "SPEEDTEST_MAX_TIME",
    "SPEEDTEST_TIMEOUT",
    "SpeedSample",
    "PingResult",
    "DnsResult",
    "SpeedTestResult",
    "build_curl_speed_command",
    "build_ping_command",
    "build_dns_command",
    "build_speedtest_script",
    "parse_curl_speed_output",
    "parse_ping_output",
    "parse_dns_output",
    "parse_speedtest_output",
    "run_speed_test",
]

#: URL загрузки Cloudflare Speed Test (10 МБ).
CLOUDFLARE_SPEED_URL = "https://speed.cloudflare.com/__down?bytes=10000000"
#: Стабильный файл Steam CDN для проверки скорости до Steam.
STEAM_CDN_URL = "https://cdn.akamai.steamstatic.com/client/installer/steam.deb"
#: Цели теста скорости: (имя, URL).
SPEEDTEST_TARGETS: tuple[tuple[str, str], ...] = (
    ("cloudflare", CLOUDFLARE_SPEED_URL),
    ("steam", STEAM_CDN_URL),
)
PING_PRIMARY_HOST = "1.1.1.1"
PING_STEAM_HOST = "cdn.akamai.steamstatic.com"
PING_HOSTS: tuple[str, ...] = (PING_PRIMARY_HOST, PING_STEAM_HOST)
DNS_HOSTS: tuple[str, ...] = ("speed.cloudflare.com", PING_STEAM_HOST)
#: Число пакетов ping.
PING_COUNT = 3
#: Максимальное время одной загрузки curl, секунд.
SPEEDTEST_MAX_TIME = 15
#: Общий таймаут SSH-команды теста, секунд.
SPEEDTEST_TIMEOUT = 60.0

_MARKER = "@@SPEEDTEST@@"
_HOST_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9.:-]*$")
_CURL_LINE_RE = re.compile(
    r"(?<![\d.])(\d{3})\s+(\d+(?:\.\d+)?)\s+(\d+(?:\.\d+)?)\s+(\d+(?:\.\d+)?)(?![\d.])"
)


# ---------------------------------------------------------------------------
# Модели данных
# ---------------------------------------------------------------------------

@dataclass
class SpeedSample:
    """Результат одной загрузки curl."""

    name: str = ""
    url: str = ""
    ok: bool = False
    http_code: int = 0
    download_mbps: float = 0.0
    time_s: float = 0.0
    bytes: int = 0
    error: str = ""


@dataclass
class PingResult:
    """Результат ping (3 пакета)."""

    host: str = ""
    transmitted: int = 0
    received: int = 0
    loss_percent: float = 0.0
    min_ms: Optional[float] = None
    avg_ms: Optional[float] = None
    max_ms: Optional[float] = None


@dataclass
class DnsResult:
    """Результат разрешения имени (getent + время)."""

    host: str = ""
    address: str = ""
    time_ms: Optional[float] = None
    ok: bool = False


@dataclass
class SpeedTestResult:
    """Итог теста скорости до интернета и Steam CDN."""

    cloudflare: Optional[SpeedSample] = None
    steam: Optional[SpeedSample] = None
    ping_cloudflare: Optional[PingResult] = None
    ping_steam: Optional[PingResult] = None
    dns_cloudflare: Optional[DnsResult] = None
    dns_steam: Optional[DnsResult] = None
    raw: str = field(default="", repr=False, compare=False)

    @property
    def cloudflare_mbps(self) -> float:
        """Скорость до Cloudflare в Мбит/с (0.0, если тест не удался)."""
        sample = self.cloudflare
        return float(sample.download_mbps) if sample is not None and sample.ok else 0.0

    @property
    def steam_mbps(self) -> float:
        """Скорость до Steam CDN в Мбит/с (0.0, если тест не удался)."""
        sample = self.steam
        return float(sample.download_mbps) if sample is not None and sample.ok else 0.0

    @property
    def download_mbps(self) -> float:
        """Основная скорость загрузки: Cloudflare, иначе Steam CDN."""
        if self.cloudflare_mbps > 0:
            return self.cloudflare_mbps
        return self.steam_mbps

    @property
    def ping_ms(self) -> Optional[float]:
        """Задержка до 1.1.1.1 (avg), иначе до Steam CDN."""
        for ping in (self.ping_cloudflare, self.ping_steam):
            if ping is not None and ping.avg_ms is not None:
                return float(ping.avg_ms)
        return None

    @property
    def dns_ms(self) -> Optional[float]:
        """Среднее время DNS-разрешения по успешным замерам."""
        times = [
            float(item.time_ms)
            for item in (self.dns_cloudflare, self.dns_steam)
            if item is not None and item.ok and item.time_ms is not None
        ]
        if not times:
            return None
        return sum(times) / len(times)

    @property
    def has_data(self) -> bool:
        """Есть ли в результате хоть одна разобранная секция."""
        return any(
            item is not None
            for item in (
                self.cloudflare,
                self.steam,
                self.ping_cloudflare,
                self.ping_steam,
                self.dns_cloudflare,
                self.dns_steam,
            )
        )


# ---------------------------------------------------------------------------
# Валидация и построители команд
# ---------------------------------------------------------------------------

def _validate_host(host: Any) -> str:
    value = str(host or "").strip()
    if not value or not _HOST_RE.match(value):
        raise ValueError(f"Некорректный сетевой адрес: {host!r}")
    return value


def _validate_url(url: Any) -> str:
    value = str(url or "").strip()
    if (
        not (value.startswith("http://") or value.startswith("https://"))
        or any(ch.isspace() for ch in value)
        or "'" in value
        or '"' in value
    ):
        raise ValueError(f"Некорректный URL для теста скорости: {url!r}")
    return value


def build_curl_speed_command(url: str, max_time: Any = SPEEDTEST_MAX_TIME) -> str:
    """Команда загрузки URL через ``curl`` с выводом кода/скорости/времени/размера.

    Формат вывода: ``http_code speed_download(B/s) time_total(s) size_download(B)``.
    """
    target = _validate_url(url)
    if isinstance(max_time, bool):
        raise ValueError(f"Некорректный таймаут curl: {max_time!r}")
    try:
        limit = int(max_time)
    except (TypeError, ValueError):
        raise ValueError(f"Некорректный таймаут curl: {max_time!r}") from None
    if not (1 <= limit <= 120):
        raise ValueError(f"Таймаут curl должен быть от 1 до 120 с, получено {max_time!r}")
    return (
        "curl -fsSL -o /dev/null "
        "-w '%{http_code} %{speed_download} %{time_total} %{size_download}' "
        f"--max-time {limit} {shlex.quote(target)}"
    )


def build_ping_command(host: str, count: Any = PING_COUNT) -> str:
    """Команда ping: ``count`` пакетов, числовой вывод, краткая статистика."""
    target = _validate_host(host)
    if isinstance(count, bool):
        raise ValueError(f"Некорректное число пакетов ping: {count!r}")
    try:
        packets = int(count)
    except (TypeError, ValueError):
        raise ValueError(f"Некорректное число пакетов ping: {count!r}") from None
    if not (1 <= packets <= 10):
        raise ValueError(f"Число пакетов ping должно быть от 1 до 10, получено {count!r}")
    return f"ping -n -c {packets} -W 2 -q {shlex.quote(target)} 2>&1"


def build_dns_command(host: str) -> str:
    """Команда DNS-разрешения ``getent ahosts`` с замером времени в мс.

    Печатает строку ``<ip|-> <ms|-> <rc>``.
    """
    target = _validate_host(host)
    return (
        "t0=$(date +%s%N 2>/dev/null); "
        f'RES="$(getent ahosts {shlex.quote(target)} 2>/dev/null)"; RC=$?; '
        "IP=\"$(printf '%s\\n' \"$RES\" | awk 'NR==1{print $1}')\"; "
        "t1=$(date +%s%N 2>/dev/null); "
        "MS=-; "
        "case \"$t0\" in ''|*[!0-9]*) t0='';; esac; "
        "case \"$t1\" in ''|*[!0-9]*) t1='';; esac; "
        "if [ -n \"$t0\" ] && [ -n \"$t1\" ]; then MS=$(( (t1 - t0) / 1000000 )); fi; "
        "printf '%s %s %s\\n' \"${IP:--}\" \"$MS\" \"$RC\""
    )


def build_speedtest_script() -> str:
    """Полный shell-скрипт теста (ping + DNS + curl) с маркерами секций."""
    lines: list[str] = []
    for host in PING_HOSTS:
        lines.append(f"printf '{_MARKER}ping {_validate_host(host)}\\n'")
        lines.append(build_ping_command(host))
        lines.append("printf '\\n'")
    for host in DNS_HOSTS:
        lines.append(f"printf '{_MARKER}dns {_validate_host(host)}\\n'")
        lines.append(build_dns_command(host))
        lines.append("printf '\\n'")
    for name, url in SPEEDTEST_TARGETS:
        lines.append(f"printf '{_MARKER}curl {name}\\n'")
        lines.append(build_curl_speed_command(url))
        lines.append("printf '\\n'")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Чистые парсеры
# ---------------------------------------------------------------------------

def _to_float(value: Any) -> Optional[float]:
    try:
        number = float(str(value).strip())
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def parse_curl_speed_output(
    text: str, name: str = "", url: str = ""
) -> Optional[SpeedSample]:
    """Разобрать вывод ``curl -w '%{http_code} %{speed_download} %{time_total} %{size_download}'``.

    Скорость переводится из байт/с в Мбит/с (×8 / 1 000 000). Если строки с
    числовыми полями нет — возвращается ``None``.
    """
    raw = str(text or "").replace("\r", "\n")
    match = _CURL_LINE_RE.search(raw)
    if not match:
        return None
    http_code = int(match.group(1))
    speed_bps = _to_float(match.group(2)) or 0.0
    time_s = _to_float(match.group(3)) or 0.0
    size_bytes = _to_float(match.group(4)) or 0.0
    mbps = max(0.0, speed_bps) * 8.0 / 1_000_000.0
    return SpeedSample(
        name=name,
        url=url,
        ok=200 <= http_code < 400,
        http_code=http_code,
        download_mbps=mbps,
        time_s=time_s,
        bytes=int(round(max(0.0, size_bytes))),
    )


def parse_ping_output(text: str) -> Optional[PingResult]:
    """Разобрать вывод ``ping -c 3 -q`` (rtt/round-trip, потери пакетов)."""
    raw = str(text or "").replace("\r\n", "\n").replace("\r", "\n")
    if not raw.strip():
        return None
    result = PingResult()
    found = False

    loss_match = re.search(r"(\d+(?:\.\d+)?)%\s+packet\s+loss", raw)
    if loss_match:
        result.loss_percent = _to_float(loss_match.group(1)) or 0.0
        found = True
    counts = re.search(
        r"(\d+)\s+packets\s+transmitted,\s*(\d+)\s+(?:packets\s+)?received", raw
    )
    if counts:
        result.transmitted = int(counts.group(1))
        result.received = int(counts.group(2))
        found = True
    rtt = re.search(
        r"(?:rtt|round-trip)\s+min/avg/max(?:/mdev)?\s*=\s*"
        r"([\d.]+)/([\d.]+)/([\d.]+)",
        raw,
    )
    if rtt:
        result.min_ms = _to_float(rtt.group(1))
        result.avg_ms = _to_float(rtt.group(2))
        result.max_ms = _to_float(rtt.group(3))
        found = True
    host_match = re.search(r"PING\s+(\S+)\s+\(", raw)
    if host_match:
        result.host = host_match.group(1)
    return result if found else None


def parse_dns_output(text: str, host: str = "") -> Optional[DnsResult]:
    """Разобрать строку ``<ip|-> <ms|-> <rc>`` вывода :func:`build_dns_command`."""
    line = ""
    for raw_line in str(text or "").replace("\r", "\n").splitlines():
        stripped = raw_line.strip()
        if stripped:
            line = stripped
            break
    if not line:
        return None
    tokens = line.split()
    address = tokens[0]
    if address in ("-", "—", "none"):
        address = ""
    time_ms: Optional[float] = None
    if len(tokens) >= 2 and tokens[1] not in ("-", "—"):
        time_ms = _to_float(tokens[1])
    rc: Optional[int] = None
    if len(tokens) >= 3:
        try:
            rc = int(tokens[2])
        except ValueError:
            rc = None
    ok = bool(address) and (rc in (None, 0))
    return DnsResult(host=host, address=address, time_ms=time_ms, ok=ok)


def _split_sections(text: str) -> dict[tuple[str, str], str]:
    """Разбить вывод по строкам-маркерам ``@@SPEEDTEST@@<kind> <arg>``."""
    sections: dict[tuple[str, str], list[str]] = {}
    current: Optional[tuple[str, str]] = None
    raw = str(text or "").replace("\r\n", "\n").replace("\r", "\n")
    for line in raw.splitlines():
        if line.startswith(_MARKER):
            header = line[len(_MARKER):].strip()
            parts = header.split(None, 1)
            kind = parts[0] if parts else ""
            arg = parts[1].strip() if len(parts) > 1 else ""
            current = (kind, arg)
            sections.setdefault(current, [])
            continue
        if current is not None:
            sections[current].append(line)
    return {key: "\n".join(lines) for key, lines in sections.items()}


def parse_speedtest_output(text: str) -> SpeedTestResult:
    """Разобрать полный вывод :func:`build_speedtest_script` в :class:`SpeedTestResult`."""
    raw = str(text or "")
    result = SpeedTestResult(raw=raw)
    targets = dict(SPEEDTEST_TARGETS)
    for (kind, arg), body in _split_sections(raw).items():
        if kind == "ping":
            ping = parse_ping_output(body)
            if ping is not None:
                if not ping.host:
                    ping.host = arg
                if arg == PING_PRIMARY_HOST:
                    result.ping_cloudflare = ping
                elif arg == PING_STEAM_HOST:
                    result.ping_steam = ping
        elif kind == "dns":
            dns = parse_dns_output(body, host=arg)
            if dns is not None:
                if arg == PING_STEAM_HOST:
                    result.dns_steam = dns
                elif arg in DNS_HOSTS:
                    result.dns_cloudflare = dns
        elif kind == "curl":
            url = targets.get(arg, "")
            sample = parse_curl_speed_output(body, name=arg, url=url)
            if sample is None:
                first_line = next(
                    (line.strip() for line in body.splitlines() if line.strip()), ""
                )
                sample = SpeedSample(
                    name=arg,
                    url=url,
                    ok=False,
                    error=first_line or "нет ответа curl",
                )
            elif not sample.ok and not sample.error:
                sample.error = f"HTTP {sample.http_code}"
            if arg == "cloudflare":
                result.cloudflare = sample
            elif arg == "steam":
                result.steam = sample
    return result


# ---------------------------------------------------------------------------
# Выполнение на Deck
# ---------------------------------------------------------------------------

def run_speed_test(ssh: DeckSSH, timeout: float = SPEEDTEST_TIMEOUT) -> SpeedTestResult:
    """Запустить тест скорости на Deck и вернуть разобранный результат.

    Отдельные неудачные проверки (недоступный Steam CDN, ICMP, DNS) не роняют
    весь тест — соответствующие поля остаются пустыми/``ok=False``.

    Raises:
        DeckSSHError: SSH-команда не выполнилась и не вернула разбираемых данных.
    """
    result = ssh.exec(build_speedtest_script(), timeout=timeout)
    parsed = parse_speedtest_output(result.stdout or "")
    if not parsed.has_data and result.exit_code != 0:
        details = (result.stderr or result.stdout or "").strip()
        suffix = details if details else f"код возврата {result.exit_code}"
        raise DeckSSHError(f"Не удалось выполнить тест скорости на Deck: {suffix}")
    return parsed
