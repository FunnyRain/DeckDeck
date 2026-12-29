"""Автопоиск Steam Deck в локальной сети и Wake-on-LAN.

* :func:`local_ipv4_candidates` — приватные IPv4-адреса локальных интерфейсов
  (LAN в приоритете над VPN); :func:`detect_local_ipv4` — первый кандидат;
* :func:`subnet_hosts` — список адресов для указанной подсети;
* :func:`scan_ssh_hosts` — параллельное сканирование подсетей с обязательной
  проверкой SSH-баннера (отсекает ложные «открытые порты» VPN/прокси);
* :func:`build_magic_packet` / :func:`send_magic_packet` — Wake-on-LAN.
"""

from __future__ import annotations

import ipaddress
import re
import socket
from concurrent.futures import ThreadPoolExecutor
from typing import Iterable, Optional

__all__ = [
    "local_ipv4_candidates",
    "detect_local_ipv4",
    "subnet_hosts",
    "scan_ssh_hosts",
    "build_magic_packet",
    "send_magic_packet",
]

_MAC_CLEAN_RE = re.compile(r"[\s:.\-]")
_HEX_DIGITS = frozenset("0123456789abcdefABCDEF")

#: Приоритет приватных подсетей для :func:`local_ipv4_candidates`:
#: сначала домашний LAN (192.168/16), затем 10/8, затем 172.16/12.
_PRIVATE_PRIORITY_NETWORKS: tuple[ipaddress.IPv4Network, ...] = (
    ipaddress.IPv4Network("192.168.0.0/16"),
    ipaddress.IPv4Network("10.0.0.0/8"),
    ipaddress.IPv4Network("172.16.0.0/12"),
)
#: Максимальная длина SSH-баннера, читаемого при проверке хоста (байт).
_SSH_BANNER_READ = 64
#: Префикс, с которого обязан начинаться ответ SSH-сервера.
_SSH_BANNER_PREFIX = b"SSH-"


def _udp_route_ipv4() -> str:
    """Локальный IPv4, выбранный ядром для маршрута к 8.8.8.8 (UDP-трюк).

    Пакеты не отправляются: ``connect`` на UDP-сокете лишь выбирает маршрут и
    локальный адрес. При любой ошибке возвращается ``""``.
    """
    sock: Optional[socket.socket] = None
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.settimeout(0.5)
        sock.connect(("8.8.8.8", 80))
        return str(sock.getsockname()[0])
    except Exception:
        return ""
    finally:
        if sock is not None:
            try:
                sock.close()
            except Exception:
                pass


def _is_usable_private_ipv4(ip: ipaddress.IPv4Address) -> bool:
    """Приватный IPv4, пригодный для сканирования (не loopback/link-local/0.0.0.0)."""
    if ip.is_loopback or ip.is_link_local or ip.is_unspecified:
        return False
    return bool(ip.is_private)


def _candidate_priority(ip: ipaddress.IPv4Address) -> int:
    """Группа приоритета: 0 — 192.168/16, 1 — 10/8, 2 — 172.16/12, 3 — прочие."""
    for index, network in enumerate(_PRIVATE_PRIORITY_NETWORKS):
        if ip in network:
            return index
    return len(_PRIVATE_PRIORITY_NETWORKS)


def local_ipv4_candidates() -> list[str]:
    """Собрать приватные IPv4-адреса локальных интерфейсов (LAN в приоритете).

    Источники: ``socket.gethostbyname_ex(socket.gethostname())[2]`` (адреса
    всех локальных интерфейсов) и UDP-трюк (адрес маршрута по умолчанию).
    Оставляются только ``ipaddress.ip_address(ip).is_private``; исключаются
    loopback, link-local (169.254/16), неопределённые (0.0.0.0) и дубликаты.
    Публичные адреса (например, 26.40.* от Radmin VPN) отбрасываются.

    Порядок: сначала ``192.168.*``, затем ``10.*``, затем ``172.16–31.*``,
    затем прочие приватные; внутри группы сохраняется порядок обнаружения.

    Функция никогда не выбрасывает исключений (при отсутствии сети — ``[]``).
    """
    raw: list[str] = []
    try:
        _, _, addresses = socket.gethostbyname_ex(socket.gethostname())
        if addresses:
            raw.extend(str(address) for address in addresses)
    except Exception:
        pass
    udp_address = _udp_route_ipv4()
    if udp_address:
        raw.append(udp_address)

    seen: set[str] = set()
    found: list[tuple[int, int, str]] = []
    for order, text in enumerate(raw):
        try:
            ip = ipaddress.IPv4Address(str(text).strip())
        except ValueError:
            continue
        if not _is_usable_private_ipv4(ip):
            continue
        value = str(ip)
        if value in seen:
            continue
        seen.add(value)
        found.append((_candidate_priority(ip), order, value))

    found.sort(key=lambda item: (item[0], item[1]))
    return [value for _, _, value in found]


def detect_local_ipv4() -> str:
    """Основной локальный IPv4-адрес машины (первый из :func:`local_ipv4_candidates`).

    Благодаря приоритету кандидатов возвращается адрес домашней LAN-подсети
    (``192.168.*`` и т.п.), а не VPN-адаптера. Если адресов нет — ``""``.
    Исключения не выбрасываются.
    """
    candidates = local_ipv4_candidates()
    return candidates[0] if candidates else ""


def subnet_hosts(subnet: Optional[str] = None, local_ip: Optional[str] = None) -> list[str]:
    """Список IPv4-адресов для сканирования по описанию подсети.

    Поддерживаются форматы: ``None`` (авто /24 от :func:`detect_local_ipv4` или
    ``local_ip``), ``"192.168.1"`` (три октета), ``"192.168.1.0/24"`` (CIDR),
    ``"192.168.1.10"`` (IP — берётся его /24). Для сетей шире /24 сканируется
    только первая /24 (не более 254 адресов). Пустой результат — если не
    удалось определить локальный IP.

    Raises:
        ValueError: некорректная подсеть.
    """
    text = (subnet or "").strip()
    if not text:
        local = local_ip if local_ip is not None else detect_local_ipv4()
        try:
            ip = ipaddress.IPv4Address(str(local).strip())
        except ValueError:
            return []
        if ip.is_loopback or ip.is_unspecified:
            return []
        network = ipaddress.IPv4Network(f"{ip}/24", strict=False)
    elif "/" in text:
        network = ipaddress.IPv4Network(text, strict=False)
    else:
        parts = text.split(".")
        if len(parts) == 3 and all(part.isdigit() for part in parts):
            network = ipaddress.IPv4Network(f"{text}.0/24", strict=False)
        elif len(parts) == 4 and all(part.isdigit() for part in parts):
            network = ipaddress.IPv4Network(f"{text}/24", strict=False)
        else:
            raise ValueError(
                f"Некорректная подсеть: {subnet!r} (пример: 192.168.1 или 192.168.1.0/24)"
            )
    if network.prefixlen < 24:
        octets = str(network.network_address).split(".")
        network = ipaddress.IPv4Network(".".join(octets[:3] + ["0"]) + "/24")
    return [str(host) for host in network.hosts()]


def _unique_candidate_networks(candidates: Iterable[str]) -> list[ipaddress.IPv4Network]:
    """Уникальные /24-подсети для списка IPv4-кандидатов (порядок сохраняется)."""
    networks: list[ipaddress.IPv4Network] = []
    for text in candidates:
        try:
            ip = ipaddress.IPv4Address(str(text).strip())
        except ValueError:
            continue
        network = ipaddress.IPv4Network(f"{ip}/24", strict=False)
        if network not in networks:
            networks.append(network)
    return networks


def _auto_scan_hosts() -> list[str]:
    """Хосты всех уникальных /24-подсетей из :func:`local_ipv4_candidates` (без дублей)."""
    hosts: list[str] = []
    seen: set[str] = set()
    for network in _unique_candidate_networks(local_ipv4_candidates()):
        for host in network.hosts():
            value = str(host)
            if value not in seen:
                seen.add(value)
                hosts.append(value)
    return hosts


def _probe_ssh(ip: str, port: int, timeout: float) -> bool:
    """Проверить, что на хосте открыт TCP-порт и отвечает SSH-сервер.

    Сначала выполняется TCP connect с таймаутом ``timeout``; затем на сокет
    ставится таймаут ``min(0.6, timeout + 0.25)`` и читается до 64 байт
    приветствия. Хост считается подходящим только если прочитанные данные
    начинаются с ``b"SSH-"``. Любая ошибка/таймаут/мусор → ``False``
    (это отсекает ложные «открытые порты» виртуальных VPN/прокси-адаптеров).
    """
    sock: Optional[socket.socket] = None
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.settimeout(timeout)
        if sock.connect_ex((ip, port)) != 0:
            return False
        sock.settimeout(min(0.6, timeout + 0.25))
        banner = b""
        # Обычно SSH-баннер приходит целиком одним recv; на случай разбиения
        # на несколько пакетов дочитываем первые 4 байта (не более 64 всего).
        while len(banner) < len(_SSH_BANNER_PREFIX):
            part = sock.recv(_SSH_BANNER_READ - len(banner))
            if not isinstance(part, (bytes, bytearray)) or not part:
                break
            banner += bytes(part)
        return banner.startswith(_SSH_BANNER_PREFIX)
    except Exception:
        return False
    finally:
        if sock is not None:
            try:
                sock.close()
            except Exception:
                pass


def scan_ssh_hosts(
    subnet: Optional[str] = None,
    port: int = 22,
    timeout: float = 0.35,
    max_workers: int = 64,
) -> list[str]:
    """Найти хосты с SSH-сервером (по TCP-подключению и SSH-баннеру).

    Args:
        subnet: ``"192.168.1"``, ``"192.168.1.0/24"`` или ``None`` — авто:
            сканируются уникальные /24 из **всех** адресов
            :func:`local_ipv4_candidates` (несколько интерфейсов, включая
            VPN — ложные срабатывания отсеиваются проверкой баннера).
        port: проверяемый TCP-порт.
        timeout: таймаут TCP connect на хост, сек.
        max_workers: число потоков (ограничивается 1..256).

    Returns:
        Отсортированный по числовому значению IPv4-адресов список хостов,
        ответивших SSH-баннером (``b"SSH-"``).

    Raises:
        ValueError: некорректный порт или явно заданная подсеть.
    """
    try:
        port_int = int(port)
    except (TypeError, ValueError):
        raise ValueError(f"Некорректный порт: {port!r}") from None
    if not 1 <= port_int <= 65535:
        raise ValueError(f"Порт вне диапазона: {port_int}")
    try:
        timeout_f = max(0.02, float(timeout))
    except (TypeError, ValueError):
        timeout_f = 0.35
    try:
        workers = max(1, min(256, int(max_workers)))
    except (TypeError, ValueError):
        workers = 64

    if subnet is None or not str(subnet).strip():
        hosts = _auto_scan_hosts()
    else:
        hosts = subnet_hosts(subnet)
    if not hosts:
        return []

    found: list[str] = []
    with ThreadPoolExecutor(max_workers=min(workers, len(hosts))) as executor:
        futures = [executor.submit(_probe_ssh, ip, port_int, timeout_f) for ip in hosts]
        for ip, future in zip(hosts, futures):
            try:
                if future.result():
                    found.append(ip)
            except Exception:
                continue
    found.sort(key=lambda value: int(ipaddress.IPv4Address(value)))
    return found


def _normalize_mac(mac: str) -> str:
    """Нормализовать MAC (``:``, ``-``, ``.``, пробелы) в 12 hex-цифр нижнего регистра."""
    if not isinstance(mac, str):
        raise ValueError(f"Некорректный MAC-адрес: {mac!r}")
    cleaned = _MAC_CLEAN_RE.sub("", mac.strip())
    if len(cleaned) != 12 or any(ch not in _HEX_DIGITS for ch in cleaned):
        raise ValueError(f"Некорректный MAC-адрес: {mac!r}")
    return cleaned.lower()


def build_magic_packet(mac: str) -> bytes:
    """Собрать Wake-on-LAN magic packet: 6×0xFF + 16×MAC (102 байта).

    Допускаются разделители ``:``, ``-``, ``.`` и пробелы; регистр любой.

    Raises:
        ValueError: MAC-адрес некорректен.
    """
    hex_mac = _normalize_mac(mac)
    mac_bytes = bytes.fromhex(hex_mac)
    return b"\xff" * 6 + mac_bytes * 16


def send_magic_packet(
    mac: str, broadcast: str = "255.255.255.255", port: int = 9
) -> None:
    """Отправить Wake-on-LAN magic packet широковещательным UDP-датаграммой.

    Raises:
        ValueError: некорректный MAC или порт.
        OSError: ошибка сокета/отправки.
    """
    packet = build_magic_packet(mac)
    try:
        port_int = int(port)
    except (TypeError, ValueError):
        raise ValueError(f"Некорректный порт: {port!r}") from None
    if not 1 <= port_int <= 65535:
        raise ValueError(f"Порт вне диапазона: {port_int}")
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        sock.sendto(packet, (str(broadcast), port_int))
    finally:
        sock.close()
