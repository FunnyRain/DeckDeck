"""Wi-Fi и сеть Steam Deck: интерфейсы, SSID/сигнал, ping.

Источники на Deck: ``ip -4 -o addr show scope global``, ``ip route show default``,
``/sys/class/net/*/address``, ``iw dev``, ``nmcli -t -f active,ssid,signal,rate
dev wifi``, ``/proc/net/wireless``, ``uname -n``. Отсутствие любого источника
(или утилиты) не приводит к падению — соответствующие поля пустые/``None``.
"""

from __future__ import annotations

import ipaddress
import re
from dataclasses import dataclass
from typing import Iterable, Optional

from .ssh_client import DeckSSHError, DeckSSH

__all__ = [
    "NetInterface",
    "NetworkInfo",
    "parse_ip_addr",
    "parse_iw_dev",
    "parse_ping_output",
    "parse_default_gateway",
    "parse_nmcli_wifi",
    "parse_proc_wireless",
    "parse_network_info_output",
    "validate_ping_host",
    "build_ping_command",
    "NETWORK_INFO_SCRIPT",
]


@dataclass
class NetInterface:
    """Сетевой интерфейс Deck с IPv4-адресом."""

    name: str
    ipv4: str
    cidr: str
    mac: str
    is_wireless: bool


# ---------------------------------------------------------------------------
# Удалённый скрипт сбора сетевой информации (один SSH exec)
# ---------------------------------------------------------------------------

_NETWORK_INFO_BODY = r"""
printf '@@HOSTNAME@@%s\n' "$(uname -n 2>/dev/null || cat /proc/sys/kernel/hostname 2>/dev/null)"
printf '@@IPADDR_BEGIN@@\n'; LC_ALL=C ip -4 -o addr show scope global 2>/dev/null; printf '@@IPADDR_END@@\n'
printf '@@ROUTE_BEGIN@@\n'; LC_ALL=C ip route show default 2>/dev/null; printf '@@ROUTE_END@@\n'
printf '@@IW_BEGIN@@\n'; LC_ALL=C iw dev 2>/dev/null; printf '@@IW_END@@\n'
printf '@@NMCLI_BEGIN@@\n'; LC_ALL=C nmcli -t -f active,ssid,signal,rate dev wifi 2>/dev/null; printf '@@NMCLI_END@@\n'
printf '@@WIRELESS_BEGIN@@\n'; cat /proc/net/wireless 2>/dev/null; printf '@@WIRELESS_END@@\n'
for n in /sys/class/net/*; do
  [ -d "$n" ] || continue
  N="${n##*/}"
  printf '@@NETDEV@@%s|%s|%s\n' "$N" "$(cat "$n/address" 2>/dev/null)" "$([ -d "$n/wireless" ] && echo 1 || echo 0)"
done
"""

#: Готовый shell-скрипт для :meth:`NetworkInfo.get_info`.
NETWORK_INFO_SCRIPT = _NETWORK_INFO_BODY.strip()


# ---------------------------------------------------------------------------
# Чистые парсеры
# ---------------------------------------------------------------------------

def parse_ip_addr(
    text: str, wireless: Optional[Iterable[str]] = None
) -> list[NetInterface]:
    """Разобрать вывод ``ip -4 -o addr show scope global``.

    Args:
        text: вывод команды.
        wireless: имена беспроводных интерфейсов; если не заданы, беспроводным
            считается интерфейс с именем, начинающимся на ``wl``.

    Returns:
        Список :class:`NetInterface` (``mac`` заполняется отдельно в
        :func:`parse_network_info_output`).
    """
    wireless_set: Optional[set[str]] = (
        {str(name) for name in wireless} if wireless is not None else None
    )
    result: list[NetInterface] = []
    for raw_line in (text or "").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        tokens = line.split()
        if len(tokens) < 4:
            continue
        if tokens[0].rstrip(":").isdigit():
            if len(tokens) < 3:
                continue
            raw_name = tokens[1]
        else:
            raw_name = tokens[0]
        if "inet" not in tokens:
            continue
        name = raw_name.split("@", 1)[0]
        inet_index = tokens.index("inet")
        if inet_index + 1 >= len(tokens):
            continue
        cidr_token = tokens[inet_index + 1]
        if "/" not in cidr_token:
            continue
        try:
            interface = ipaddress.IPv4Interface(cidr_token)
        except ValueError:
            continue
        if interface.ip.is_loopback:
            continue
        ipv4 = str(interface.ip)
        cidr = f"{ipv4}/{interface.network.prefixlen}"
        is_wireless = (
            name in wireless_set if wireless_set is not None else name.startswith("wl")
        )
        result.append(
            NetInterface(
                name=name,
                ipv4=ipv4,
                cidr=cidr,
                mac="",
                is_wireless=bool(is_wireless),
            )
        )
    return result


def _empty_iw_info() -> dict:
    return {
        "interface": "",
        "addr": "",
        "ssid": "",
        "channel": "",
        "freq_mhz": None,
        "txpower_dbm": None,
    }


def parse_iw_dev(text: str) -> dict:
    """Разобрать вывод ``iw dev``.

    Возвращает словарь с ключами ``interface``, ``addr``, ``ssid``, ``channel``,
    ``freq_mhz``, ``txpower_dbm``. Если интерфейсов несколько, выбирается блок
    с непустым SSID (иначе первый).
    """
    blocks: list[dict] = []
    current: Optional[dict] = None
    for raw_line in (text or "").splitlines():
        line = raw_line.rstrip("\r").strip()
        if not line:
            continue
        if line.startswith("Interface "):
            current = _empty_iw_info()
            current["interface"] = line[len("Interface "):].strip()
            blocks.append(current)
            continue
        if current is None:
            continue
        if line.startswith("addr "):
            current["addr"] = line[len("addr "):].strip()
        elif line.startswith("ssid "):
            value = line[len("ssid "):].strip().strip("\x00").strip()
            current["ssid"] = value
        elif line.startswith("channel "):
            match = re.match(r"channel\s+(\S+)\s+\((\d+)\s*MHz\)", line)
            if match:
                current["channel"] = match.group(1)
                try:
                    current["freq_mhz"] = int(match.group(2))
                except ValueError:
                    pass
            else:
                parts = line.split()
                if len(parts) >= 2:
                    current["channel"] = parts[1]
        elif line.startswith("txpower "):
            match = re.search(r"txpower\s+(-?[\d.]+)", line)
            if match:
                try:
                    current["txpower_dbm"] = float(match.group(1))
                except ValueError:
                    pass
    if not blocks:
        return _empty_iw_info()
    for block in blocks:
        if block["ssid"]:
            return block
    return blocks[0]


def parse_default_gateway(text: str) -> str:
    """Вернуть IPv4-адрес шлюза по умолчанию из ``ip route show default`` (или "")."""
    for raw_line in (text or "").splitlines():
        tokens = raw_line.split()
        if len(tokens) < 3 or tokens[0] != "default":
            continue
        if "via" not in tokens:
            continue
        index = tokens.index("via")
        if index + 1 >= len(tokens):
            continue
        candidate = tokens[index + 1]
        try:
            ipaddress.IPv4Address(candidate)
        except ValueError:
            continue
        return candidate
    return ""


def _default_route_dev(text: str) -> str:
    """Имя интерфейса из строки ``default ... dev <name>`` (или "")."""
    for raw_line in (text or "").splitlines():
        tokens = raw_line.split()
        if not tokens or tokens[0] != "default":
            continue
        if "dev" in tokens:
            index = tokens.index("dev")
            if index + 1 < len(tokens):
                return tokens[index + 1]
    return ""


def _split_nmcli_terse(line: str) -> list[str]:
    """Разбить строку terse-вывода nmcli по неэкранированным ``:``."""
    fields: list[str] = []
    buffer: list[str] = []
    i = 0
    n = len(line)
    while i < n:
        ch = line[i]
        if ch == "\\" and i + 1 < n:
            buffer.append(line[i + 1])
            i += 2
            continue
        if ch == ":":
            fields.append("".join(buffer))
            buffer = []
            i += 1
            continue
        buffer.append(ch)
        i += 1
    fields.append("".join(buffer))
    return fields


def parse_nmcli_wifi(text: str) -> dict:
    """Разобрать ``nmcli -t -f active,ssid,signal,rate dev wifi``.

    Возвращает ``{"ssid", "signal", "rate", "active"}`` для строки с
    ``active=yes``; если активной сети нет — пустые значения (``active=False``).
    Экранированные в SSID двоеточия (``\\:``) и обратные слэши разэкранируются.
    """
    result = {"ssid": "", "signal": None, "rate": "", "active": False}
    for raw_line in (text or "").splitlines():
        line = raw_line.rstrip("\r\n")
        if not line.strip():
            continue
        fields = _split_nmcli_terse(line)
        if len(fields) < 4:
            continue
        if fields[0].strip().lower() != "yes":
            continue
        signal: Optional[float] = None
        try:
            signal = float(fields[2].strip())
        except ValueError:
            signal = None
        return {
            "ssid": fields[1].strip(),
            "signal": signal,
            "rate": fields[3].strip(),
            "active": True,
        }
    return result


def parse_proc_wireless(text: str) -> tuple[Optional[float], Optional[float]]:
    """Сигнал Wi-Fi из ``/proc/net/wireless``: ``(link_percent, level_dbm)``.

    Предпочтение отдаётся интерфейсу ``wlan0``. ``level`` вне диапазона
    (-200..0 дБм) считается недоступным (например, -256 = нет данных).
    """
    candidates: list[tuple[str, float, Optional[float]]] = []
    for raw_line in (text or "").splitlines():
        line = raw_line.rstrip("\r")
        if ":" not in line:
            continue
        iface, _, data = line.partition(":")
        iface = iface.strip()
        if not iface or iface.lower() in ("inter-", "face"):
            continue
        fields = data.split()
        if len(fields) < 4:
            continue
        try:
            link = float(fields[1].rstrip("."))
        except ValueError:
            continue
        level: Optional[float] = None
        try:
            level = float(fields[2].rstrip("."))
        except ValueError:
            level = None
        candidates.append((iface, link, level))
    if not candidates:
        return None, None
    chosen = candidates[0]
    for candidate in candidates:
        if candidate[0] == "wlan0":
            chosen = candidate
            break
    _, link, level = chosen
    percent = round(max(0.0, min(100.0, link)), 1)
    dbm: Optional[float] = None
    if level is not None and -200.0 < level < 0.0:
        dbm = round(level, 1)
    return percent, dbm


def _parse_network_blocks(raw: str) -> tuple[dict[str, str], dict[str, list[str]], list[str]]:
    """Разбить вывод :data:`NETWORK_INFO_SCRIPT` на одиночные маркеры, блоки и NETDEV."""
    singles: dict[str, str] = {}
    blocks: dict[str, list[str]] = {}
    netdev_lines: list[str] = []
    current: Optional[str] = None
    for raw_line in (raw or "").splitlines():
        line = raw_line.rstrip("\r")
        if line.startswith("@@"):
            key, sep, value = line[2:].partition("@@")
            if sep:
                key = key.strip()
                if key.endswith("_BEGIN"):
                    current = key[:-6]
                    blocks.setdefault(current, [])
                    continue
                if key.endswith("_END"):
                    current = None
                    continue
                if key == "NETDEV":
                    netdev_lines.append(value)
                    continue
                if current is None:
                    singles.setdefault(key, value.strip())
                    continue
        if current is not None:
            blocks[current].append(line)
    return singles, blocks, netdev_lines


def parse_network_info_output(raw: str) -> dict:
    """Разобрать вывод :data:`NETWORK_INFO_SCRIPT` в результат :meth:`NetworkInfo.get_info`."""
    singles, blocks, netdev_lines = _parse_network_blocks(raw)
    hostname = singles.get("HOSTNAME", "").strip()

    mac_by_name: dict[str, str] = {}
    wlan_names: set[str] = set()
    for item in netdev_lines:
        parts = item.split("|")
        if len(parts) < 3:
            continue
        name = parts[0].strip()
        if not name:
            continue
        mac_by_name[name] = parts[1].strip()
        if parts[2].strip() == "1":
            wlan_names.add(name)

    iw_info = parse_iw_dev("\n".join(blocks.get("IW", [])))
    if iw_info.get("interface"):
        wlan_names.add(iw_info["interface"])

    interfaces = parse_ip_addr(
        "\n".join(blocks.get("IPADDR", [])), wireless=wlan_names or None
    )
    for interface in interfaces:
        interface.mac = mac_by_name.get(interface.name, "")

    route_text = "\n".join(blocks.get("ROUTE", []))
    gateway = parse_default_gateway(route_text)
    primary_dev = _default_route_dev(route_text)

    nmcli_info = parse_nmcli_wifi("\n".join(blocks.get("NMCLI", [])))
    wireless_pct, wireless_dbm = parse_proc_wireless("\n".join(blocks.get("WIRELESS", [])))

    ssid = iw_info.get("ssid") or (nmcli_info["ssid"] if nmcli_info["active"] else "") or ""
    signal_percent: Optional[float]
    if nmcli_info["active"] and nmcli_info["signal"] is not None:
        signal_percent = round(max(0.0, min(100.0, float(nmcli_info["signal"]))), 1)
    else:
        signal_percent = wireless_pct
    rate = nmcli_info["rate"] if nmcli_info["active"] else ""

    # Верхнеуровневый mac показывается в карточке Wi-Fi: предпочитаем wlan0,
    # затем интерфейс маршрута по умолчанию, eth0 и далее первый доступный.
    mac = ""
    candidates: list[str] = ["wlan0"]
    if primary_dev:
        candidates.append(primary_dev)
    candidates.append("eth0")
    candidates.extend(iface.name for iface in interfaces)
    candidates.extend(sorted(mac_by_name))
    for name in candidates:
        value = mac_by_name.get(name, "").strip()
        if value and value != "00:00:00:00:00:00":
            mac = value
            break

    return {
        "hostname": hostname,
        "interfaces": interfaces,
        "gateway": gateway,
        "ssid": ssid,
        "wifi_signal_percent": signal_percent,
        "wifi_signal_dbm": wireless_dbm,
        "wifi_rate": rate,
        "wifi_channel": iw_info.get("channel", "") or "",
        "wifi_freq_mhz": iw_info.get("freq_mhz"),
        "wifi_txpower_dbm": iw_info.get("txpower_dbm"),
        "mac": mac,
    }


# ---------------------------------------------------------------------------
# ping
# ---------------------------------------------------------------------------

_HOST_RE = re.compile(r"^[A-Za-z0-9.\-:]+$")
_PING_HOST_RE = re.compile(r"^PING\s+(\S+)", re.MULTILINE)
_PING_STATS_RE = re.compile(
    r"(\d+)\s+packets transmitted,\s+(\d+)\s+(?:packets\s+)?received", re.IGNORECASE
)
_PING_LOSS_RE = re.compile(r"([\d.]+)%\s+packet loss", re.IGNORECASE)
_PING_RTT_RE = re.compile(
    r"(?:rtt|round-trip)\s+min/avg/max/(?:mdev|stddev)\s*=\s*([\d.]+)/([\d.]+)/([\d.]+)",
    re.IGNORECASE,
)


def validate_ping_host(host: str) -> str:
    """Проверить и вернуть безопасный для shell хост (буквы/цифры/``.``/``:``/``-``).

    Raises:
        DeckSSHError: пустой/некорректный хост или хост, начинающийся с ``-``.
    """
    value = str(host if host is not None else "").strip()
    if (
        not value
        or len(value) > 253
        or value.startswith("-")
        or ".." in value
        or not _HOST_RE.match(value)
    ):
        raise DeckSSHError(
            f"Некорректный адрес для ping: {host!r} "
            "(допустимы буквы, цифры, точки, двоеточия и дефис)"
        )
    return value


def build_ping_command(host: str, count: int = 3, timeout_sec: float = 2.0) -> str:
    """Собрать команду Linux ping: ``ping -n -c <count> -W <сек> <host>``."""
    valid_host = validate_ping_host(host)
    try:
        count_int = max(1, int(count))
    except (TypeError, ValueError):
        count_int = 3
    try:
        wait_int = int(round(float(timeout_sec)))
    except (TypeError, ValueError):
        wait_int = 2
    wait_int = max(1, wait_int)
    return f"ping -n -c {count_int} -W {wait_int} {valid_host}"


def _empty_ping_result() -> dict:
    return {
        "host": "",
        "transmitted": 0,
        "received": 0,
        "loss_percent": 100.0,
        "min_ms": None,
        "avg_ms": None,
        "max_ms": None,
        "error": "",
    }


def parse_ping_output(text: str) -> dict:
    """Разобрать вывод Linux ping (iputils) в словарь результата.

    Ключи: ``host``, ``transmitted``, ``received``, ``loss_percent``,
    ``min_ms``, ``avg_ms``, ``max_ms``, ``error``. При 100% потерь или
    отсутствии статистики заполняется ``error`` (``loss_percent = 100.0``).
    """
    text = text or ""
    result = _empty_ping_result()
    host_match = _PING_HOST_RE.search(text)
    if host_match:
        result["host"] = host_match.group(1)

    stats = _PING_STATS_RE.search(text)
    if stats:
        transmitted = int(stats.group(1))
        received = int(stats.group(2))
        result["transmitted"] = transmitted
        result["received"] = received

        loss: Optional[float] = None
        loss_match = _PING_LOSS_RE.search(text)
        if loss_match:
            try:
                loss = float(loss_match.group(1))
            except ValueError:
                loss = None
        if loss is None:
            loss = (
                (transmitted - received) / transmitted * 100.0
                if transmitted > 0
                else 100.0
            )
        result["loss_percent"] = float(max(0.0, min(100.0, loss)))

        rtt_match = _PING_RTT_RE.search(text)
        if rtt_match:
            try:
                result["min_ms"] = float(rtt_match.group(1))
                result["avg_ms"] = float(rtt_match.group(2))
                result["max_ms"] = float(rtt_match.group(3))
            except ValueError:
                pass

        if received == 0:
            lowered = text.lower()
            if "destination host unreachable" in lowered:
                result["error"] = "Узел недоступен (Destination Host Unreachable)"
            elif "network is unreachable" in lowered:
                result["error"] = "Сеть недоступна (Network is unreachable)"
            elif "time to live exceeded" in lowered:
                result["error"] = "Превышен TTL"
            else:
                result["error"] = "Нет ответа (100% потерь пакетов)"
        return result

    # Статистики нет — ping не смог выполниться (DNS, опции, сеть).
    error_line = ""
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if line.lower().startswith("ping:"):
            error_line = line
            break
    if not error_line:
        for raw_line in text.splitlines():
            line = raw_line.strip()
            if line and not line.upper().startswith("PING"):
                error_line = line
                break
    result["error"] = error_line or "Нет вывода от ping"
    result["loss_percent"] = 100.0
    return result


class NetworkInfo:
    """Сетевая информация Steam Deck: интерфейсы, Wi-Fi, ping."""

    def __init__(self, ssh: DeckSSH) -> None:
        self.ssh = ssh

    def get_info(self) -> dict:
        """Собрать сетевую информацию одним SSH-вызовом.

        Ключи: ``hostname``, ``interfaces`` (list[NetInterface]), ``gateway``,
        ``ssid``, ``wifi_signal_percent``, ``wifi_signal_dbm``, ``wifi_rate``,
        ``wifi_channel``, ``wifi_freq_mhz``, ``wifi_txpower_dbm``, ``mac``.
        Отсутствующие источники дают ``""``/``None``.

        Raises:
            DeckSSHError / DeckConnectionError: ошибка выполнения команды.
        """
        result = self.ssh.exec(NETWORK_INFO_SCRIPT, timeout=20.0)
        return parse_network_info_output(result.stdout)

    def ping(self, host: str = "1.1.1.1", count: int = 3, timeout_sec: float = 2.0) -> dict:
        """Проверить доступность хоста через Linux ``ping``.

        Возвращает ``{"host", "transmitted", "received", "loss_percent",
        "min_ms", "avg_ms", "max_ms", "error"}``. Таймаут/недоступность не
        выбрасывают исключение — возвращается ``error`` и ``loss_percent=100.0``.

        Raises:
            DeckSSHError: некорректный адрес хоста (до выполнения команды).
        """
        valid_host = validate_ping_host(host)
        command = build_ping_command(valid_host, count, timeout_sec)
        try:
            count_int = max(1, int(count))
        except (TypeError, ValueError):
            count_int = 3
        try:
            wait_int = max(1, int(round(float(timeout_sec))))
        except (TypeError, ValueError):
            wait_int = 2
        exec_timeout = count_int * (wait_int + 1.5) + 5.0

        try:
            result = self.ssh.exec(command, timeout=exec_timeout)
        except DeckSSHError as exc:
            failed = _empty_ping_result()
            failed["host"] = valid_host
            failed["transmitted"] = count_int
            failed["error"] = str(exc)
            return failed

        combined = result.stdout or ""
        if result.stderr and result.stderr.strip():
            combined = (combined + "\n" + result.stderr) if combined.strip() else result.stderr
        parsed = parse_ping_output(combined)
        parsed["host"] = valid_host
        if not parsed["error"] and result.exit_code not in (0, 1) and parsed["received"] == 0:
            details = (result.stderr or result.stdout or "").strip()
            parsed["error"] = details[:300] or f"ping завершился с кодом {result.exit_code}"
        return parsed
