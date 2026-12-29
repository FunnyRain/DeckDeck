"""Unit-тесты core.discovery: кандидаты локальных IP, подсети, SSH-сканирование
(с моками сокетов), magic packet и детект локального IP."""

from __future__ import annotations

import ipaddress
import socket
import unittest
from unittest import mock

from steamdeck_manager.core import (
    build_magic_packet,
    detect_local_ipv4,
    scan_ssh_hosts,
    send_magic_packet,
)
from steamdeck_manager.core import discovery as discovery_module
from steamdeck_manager.core.discovery import (
    _probe_ssh,
    _udp_route_ipv4,
    local_ipv4_candidates,
)

MAC_BYTES = bytes.fromhex("aabbccddeeff")
EXPECTED_MAC = b"\xaa\xbb\xcc\xdd\xee\xff"


class TestMagicPacket(unittest.TestCase):
    def test_packet_structure(self) -> None:
        packet = build_magic_packet("AA:BB:CC:DD:EE:FF")
        self.assertEqual(len(packet), 102)
        self.assertEqual(packet[:6], b"\xff" * 6)
        self.assertEqual(packet[6:], EXPECTED_MAC * 16)
        self.assertEqual(packet, b"\xff" * 6 + MAC_BYTES * 16)

    def test_all_separators_and_case(self) -> None:
        variants = [
            "aa:bb:cc:dd:ee:ff",
            "AA-BB-CC-DD-EE-FF",
            "aabb.ccdd.eeff",
            "aa bb cc dd ee ff",
            "aabbccddeeff",
            "  AA:bb-CC.dd EE:ff  ",
            "Aa:bB-cC:dD-eE:fF",
        ]
        expected = build_magic_packet("aa:bb:cc:dd:ee:ff")
        for mac in variants:
            with self.subTest(mac=mac):
                self.assertEqual(build_magic_packet(mac), expected)

    def test_invalid_mac_raises_value_error(self) -> None:
        for bad in (
            "",
            "   ",
            "zz:bb:cc:dd:ee:ff",
            "aa:bb:cc:dd:ee",
            "aa:bb:cc:dd:ee:ff:00",
            "aabbccddeefg",
            "aa:bb:cc:dd:ee:fff",
            "aabbccddeeff00",
            "aa/bb/cc/dd/ee/ff",
            None,
            123456789012,
        ):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    build_magic_packet(bad)  # type: ignore[arg-type]


class _FakeSocket:
    def __init__(self) -> None:
        self.options: list[tuple] = []
        self.sent: list[tuple[bytes, tuple[str, int]]] = []
        self.closed = False

    def setsockopt(self, *args) -> None:
        self.options.append(args)

    def sendto(self, data: bytes, address: tuple[str, int]) -> int:
        self.sent.append((data, address))
        return len(data)

    def close(self) -> None:
        self.closed = True


class TestSendMagicPacket(unittest.TestCase):
    def test_sends_broadcast_udp(self) -> None:
        fake = _FakeSocket()
        with mock.patch.object(discovery_module.socket, "socket", return_value=fake) as sock_mock:
            send_magic_packet("AA:BB:CC:DD:EE:FF", broadcast="192.168.1.255", port=7)
        sock_mock.assert_called_once_with(socket.AF_INET, socket.SOCK_DGRAM)
        self.assertEqual(fake.options, [(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)])
        self.assertEqual(
            fake.sent, [(build_magic_packet("aa:bb:cc:dd:ee:ff"), ("192.168.1.255", 7))]
        )
        self.assertTrue(fake.closed)

    def test_defaults(self) -> None:
        fake = _FakeSocket()
        with mock.patch.object(discovery_module.socket, "socket", return_value=fake):
            send_magic_packet("aa:bb:cc:dd:ee:ff")
        self.assertEqual(fake.sent[0][1], ("255.255.255.255", 9))

    def test_invalid_inputs_do_not_open_socket(self) -> None:
        with mock.patch.object(discovery_module.socket, "socket") as sock_mock:
            with self.assertRaises(ValueError):
                send_magic_packet("bad-mac")
            with self.assertRaises(ValueError):
                send_magic_packet("aa:bb:cc:dd:ee:ff", port=0)
            with self.assertRaises(ValueError):
                send_magic_packet("aa:bb:cc:dd:ee:ff", port="abc")  # type: ignore[arg-type]
            sock_mock.assert_not_called()


class TestSubnetHosts(unittest.TestCase):
    def test_three_octets(self) -> None:
        hosts = discovery_module.subnet_hosts("192.168.1")
        self.assertEqual(len(hosts), 254)
        self.assertEqual(hosts[0], "192.168.1.1")
        self.assertEqual(hosts[-1], "192.168.1.254")

    def test_cidr_and_full_ip(self) -> None:
        expected = discovery_module.subnet_hosts("192.168.1.0/24")
        self.assertEqual(len(expected), 254)
        self.assertEqual(discovery_module.subnet_hosts("192.168.1.0/24"), expected)
        self.assertEqual(discovery_module.subnet_hosts("192.168.1.77"), expected)
        self.assertEqual(discovery_module.subnet_hosts(" 192.168.1 "), expected)

    def test_smaller_network(self) -> None:
        hosts = discovery_module.subnet_hosts("192.168.1.0/25")
        self.assertEqual(len(hosts), 126)
        self.assertEqual(hosts[0], "192.168.1.1")
        self.assertEqual(hosts[-1], "192.168.1.126")

    def test_wide_network_capped_to_24(self) -> None:
        hosts = discovery_module.subnet_hosts("10.20.0.0/16")
        self.assertEqual(len(hosts), 254)
        self.assertEqual(hosts[0], "10.20.0.1")
        self.assertEqual(hosts[-1], "10.20.0.254")

    def test_auto_from_local_ip(self) -> None:
        hosts = discovery_module.subnet_hosts(None, local_ip="192.168.5.77")
        self.assertEqual(len(hosts), 254)
        self.assertEqual(hosts[0], "192.168.5.1")
        self.assertEqual(hosts[-1], "192.168.5.254")

    def test_auto_uses_detect_function(self) -> None:
        with mock.patch.object(discovery_module, "detect_local_ipv4", return_value="10.1.2.3"):
            hosts = discovery_module.subnet_hosts(None)
        self.assertEqual(hosts[0], "10.1.2.1")
        self.assertEqual(len(hosts), 254)

    def test_auto_unavailable_returns_empty(self) -> None:
        self.assertEqual(discovery_module.subnet_hosts(None, local_ip=""), [])
        self.assertEqual(discovery_module.subnet_hosts(None, local_ip="127.0.0.1"), [])
        self.assertEqual(discovery_module.subnet_hosts(None, local_ip="garbage"), [])
        with mock.patch.object(discovery_module, "detect_local_ipv4", return_value=""):
            self.assertEqual(discovery_module.subnet_hosts(), [])

    def test_invalid_subnet(self) -> None:
        for bad in ("abc", "192.168.1.300", "999.1.1.0/24", "192.168.1.0/33", "10.0", "1.2.3.4.5"):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    discovery_module.subnet_hosts(bad)


# ===========================================================================
# local_ipv4_candidates / detect_local_ipv4
# ===========================================================================

def _patch_sources(hostname_addresses=None, udp_ip: str = "", hostname_error: bool = False):
    """Патчи источников адресов: gethostbyname_ex + UDP-трюк."""
    if hostname_error:
        gethost = mock.patch.object(
            discovery_module.socket, "gethostbyname_ex", side_effect=OSError("dns failed")
        )
    else:
        gethost = mock.patch.object(
            discovery_module.socket,
            "gethostbyname_ex",
            return_value=("PC", [], list(hostname_addresses or [])),
        )
    udp = mock.patch.object(discovery_module, "_udp_route_ipv4", return_value=udp_ip)
    return gethost, udp


class TestLocalIpv4Candidates(unittest.TestCase):
    def test_user_pc_scenario_lan_preferred_over_vpn(self) -> None:
        # Как на реальном ПК: публичный IP (8.8.4.4, отбрасывается) + 10.0.85.1 (VPN) + 192.168.1.9 (LAN);
        # UDP-трюк возвращает VPN-адрес.
        gethost, udp = _patch_sources(
            ["8.8.4.4", "10.0.85.1", "192.168.1.9"], udp_ip="10.0.85.1"
        )
        with gethost, udp:
            candidates = local_ipv4_candidates()
            self.assertEqual(candidates, ["192.168.1.9", "10.0.85.1"])
            self.assertNotIn("8.8.4.4", candidates)
            self.assertEqual(detect_local_ipv4(), "192.168.1.9")

    def test_priority_order_192_168_then_10_then_172_16(self) -> None:
        gethost, udp = _patch_sources(
            [
                "172.16.5.4",
                "10.0.0.3",
                "10.1.2.3",
                "192.168.7.2",
                "172.31.1.1",
                "192.168.0.10",
            ],
            udp_ip="10.9.9.9",
        )
        with gethost, udp:
            candidates = local_ipv4_candidates()
        self.assertEqual(
            candidates,
            [
                "192.168.7.2",
                "192.168.0.10",
                "10.0.0.3",
                "10.1.2.3",
                "10.9.9.9",
                "172.16.5.4",
                "172.31.1.1",
            ],
        )

    def test_filters_non_private_loopback_linklocal_unspecified_and_garbage(self) -> None:
        gethost, udp = _patch_sources(
            [
                "127.0.0.1",
                "169.254.10.20",
                "0.0.0.0",
                "8.8.4.4",
                "8.8.8.8",
                "fe80::1",
                "not-an-ip",
                "172.15.0.1",   # вне 172.16/12 — публичный
                "172.32.0.1",   # вне 172.16/12 — публичный
                "172.20.1.1",
                "10.5.5.5",
                "192.168.1.9",
                "192.168.1.9",  # дубликат
                "10.5.5.5",     # дубликат
            ],
            udp_ip="10.5.5.5",
        )
        with gethost, udp:
            candidates = local_ipv4_candidates()
        self.assertEqual(candidates, ["192.168.1.9", "10.5.5.5", "172.20.1.1"])

    def test_gethost_failure_falls_back_to_udp(self) -> None:
        gethost, udp = _patch_sources(udp_ip="192.168.1.9", hostname_error=True)
        with gethost, udp:
            self.assertEqual(local_ipv4_candidates(), ["192.168.1.9"])
            self.assertEqual(detect_local_ipv4(), "192.168.1.9")

    def test_udp_failure_uses_hostname_addresses(self) -> None:
        gethost, udp = _patch_sources(["192.168.1.9", "10.0.85.1"], udp_ip="")
        with gethost, udp:
            self.assertEqual(local_ipv4_candidates(), ["192.168.1.9", "10.0.85.1"])

    def test_no_sources_returns_empty(self) -> None:
        gethost, udp = _patch_sources(udp_ip="", hostname_error=True)
        with gethost, udp:
            self.assertEqual(local_ipv4_candidates(), [])
            self.assertEqual(detect_local_ipv4(), "")

    def test_unusable_sources_only_returns_empty(self) -> None:
        gethost, udp = _patch_sources(["169.254.1.2", "8.8.4.4"], udp_ip="127.0.0.1")
        with gethost, udp:
            self.assertEqual(local_ipv4_candidates(), [])
            self.assertEqual(detect_local_ipv4(), "")

    def test_detect_uses_socket_sources(self) -> None:
        # UDP-сокет возвращает 10.0.85.1, gethostbyname_ex — список с LAN-адресом
        udp_sock = mock.MagicMock()
        udp_sock.getsockname.return_value = ("10.0.85.1", 53211)
        with mock.patch.object(
            discovery_module.socket,
            "gethostbyname_ex",
            return_value=("PC", [], ["8.8.4.4", "10.0.85.1", "192.168.1.9"]),
        ), mock.patch.object(discovery_module.socket, "socket", return_value=udp_sock):
            self.assertEqual(detect_local_ipv4(), "192.168.1.9")
        udp_sock.connect.assert_called_once_with(("8.8.8.8", 80))
        udp_sock.close.assert_called_once()

    def test_udp_route_helper_with_mocked_socket(self) -> None:
        sock = mock.MagicMock()
        sock.getsockname.return_value = ("10.0.85.1", 1234)
        with mock.patch.object(discovery_module.socket, "socket", return_value=sock):
            self.assertEqual(_udp_route_ipv4(), "10.0.85.1")
        sock.connect.assert_called_once_with(("8.8.8.8", 80))
        sock.close.assert_called_once()

        with mock.patch.object(
            discovery_module.socket, "socket", side_effect=OSError("no network")
        ):
            self.assertEqual(_udp_route_ipv4(), "")

    def test_detect_real_call_does_not_raise(self) -> None:
        # UDP-трюк не отправляет пакеты; проверяем только корректность результата.
        result = detect_local_ipv4()
        self.assertIsInstance(result, str)
        if result:
            ip = ipaddress.IPv4Address(result)
            self.assertTrue(ip.is_private)
            self.assertFalse(ip.is_loopback)
            self.assertFalse(ip.is_link_local)
            self.assertFalse(ip.is_unspecified)


# ===========================================================================
# Проверка SSH-баннера (_probe_ssh)
# ===========================================================================

def _fake_socket(connect_result: int = 0, recv_chunks=None, recv_error=None):
    """MagicMock-сокет: connect_ex → connect_result, recv → чанки/ошибка."""
    sock = mock.MagicMock()
    sock.connect_ex.return_value = connect_result
    if recv_error is not None:
        sock.recv.side_effect = recv_error
    elif recv_chunks is not None:
        sock.recv.side_effect = list(recv_chunks)
    else:
        sock.recv.return_value = b"SSH-2.0-OpenSSH_10.4\r\n"
    return sock


class TestProbeSsh(unittest.TestCase):
    def test_accepts_ssh_banner(self) -> None:
        sock = _fake_socket(0, [b"SSH-2.0-OpenSSH_10.4\r\n"])
        with mock.patch.object(discovery_module.socket, "socket", return_value=sock):
            self.assertTrue(_probe_ssh("192.168.1.50", 22, 0.35))
        # ровно два вызова settimeout: connect-таймаут и таймаут чтения баннера
        self.assertEqual(
            [c.args[0] for c in sock.settimeout.call_args_list], [0.35, 0.6]
        )
        sock.connect_ex.assert_called_once_with(("192.168.1.50", 22))
        sock.recv.assert_called_once_with(64)
        sock.close.assert_called_once()

    def test_banner_timeout_is_min_06_and_timeout_plus_025(self) -> None:
        for timeout, expected_banner_timeout in (
            (0.1, 0.35),
            (0.2, 0.45),
            (0.35, 0.6),
            (0.5, 0.6),
            (1.0, 0.6),
        ):
            with self.subTest(timeout=timeout):
                sock = _fake_socket(0, [b"SSH-2.0-Test\r\n"])
                with mock.patch.object(discovery_module.socket, "socket", return_value=sock):
                    self.assertTrue(_probe_ssh("192.168.1.50", 2222, timeout))
                self.assertEqual(
                    [c.args[0] for c in sock.settimeout.call_args_list],
                    [timeout, expected_banner_timeout],
                )
                sock.connect_ex.assert_called_once_with(("192.168.1.50", 2222))

    def test_rejects_non_ssh_banner(self) -> None:
        for banner in (
            b"HTTP/1.1 400 Bad Request\r\n",
            b"220 (vsFTPd 3.0.5)\r\n",
            b"garbage",
            b"SSH",       # без дефиса — не баннер
            b"ssh-2.0",   # регистр важен
            b"",
            b"\x00\x01\x02\x03",
        ):
            with self.subTest(banner=banner):
                sock = _fake_socket(0, [banner])
                with mock.patch.object(discovery_module.socket, "socket", return_value=sock):
                    self.assertFalse(_probe_ssh("10.0.85.2", 22, 0.35))
                sock.close.assert_called_once()

    def test_rejects_banner_timeout(self) -> None:
        sock = _fake_socket(0, recv_error=socket.timeout("timed out"))
        with mock.patch.object(discovery_module.socket, "socket", return_value=sock):
            self.assertFalse(_probe_ssh("10.0.85.2", 22, 0.35))
        sock.close.assert_called_once()

    def test_rejects_when_connect_fails_without_reading(self) -> None:
        sock = _fake_socket(111)  # connection refused
        with mock.patch.object(discovery_module.socket, "socket", return_value=sock):
            self.assertFalse(_probe_ssh("10.0.85.3", 22, 0.35))
        sock.recv.assert_not_called()
        self.assertEqual(
            [c.args[0] for c in sock.settimeout.call_args_list], [0.35]
        )
        sock.close.assert_called_once()

    def test_handles_socket_errors(self) -> None:
        with mock.patch.object(
            discovery_module.socket, "socket", side_effect=OSError("no socket")
        ):
            self.assertFalse(_probe_ssh("192.168.1.50", 22, 0.35))

        sock = _fake_socket(0)
        sock.connect_ex.side_effect = OSError("connect failed")
        with mock.patch.object(discovery_module.socket, "socket", return_value=sock):
            self.assertFalse(_probe_ssh("192.168.1.50", 22, 0.35))
        sock.close.assert_called_once()

    def test_split_banner_across_packets(self) -> None:
        sock = _fake_socket(0, [b"SS", b"H-2.0-OpenSSH_10.4\r\n"])
        with mock.patch.object(discovery_module.socket, "socket", return_value=sock):
            self.assertTrue(_probe_ssh("192.168.1.50", 22, 0.35))
        self.assertEqual([c.args[0] for c in sock.recv.call_args_list], [64, 62])

    def test_short_prefix_then_eof_is_rejected(self) -> None:
        sock = _fake_socket(0, [b"SSH", b""])
        with mock.patch.object(discovery_module.socket, "socket", return_value=sock):
            self.assertFalse(_probe_ssh("192.168.1.50", 22, 0.35))
        sock.close.assert_called_once()

    def test_exact_prefix_is_accepted(self) -> None:
        sock = _fake_socket(0, [b"SSH-"])
        with mock.patch.object(discovery_module.socket, "socket", return_value=sock):
            self.assertTrue(_probe_ssh("192.168.1.50", 22, 0.35))
        sock.recv.assert_called_once_with(64)


# ===========================================================================
# scan_ssh_hosts: несколько /24, SSH-баннер, сортировка
# ===========================================================================

class TestScanSshHosts(unittest.TestCase):
    def test_auto_scans_all_candidate_subnets(self) -> None:
        open_hosts = {"192.168.1.50", "10.0.85.20"}
        probed: list[tuple[str, int, float]] = []

        def fake_probe(ip: str, port: int, timeout: float) -> bool:
            probed.append((ip, port, timeout))
            return ip in open_hosts

        with mock.patch.object(
            discovery_module, "local_ipv4_candidates", return_value=["192.168.1.9", "10.0.85.1"]
        ), mock.patch.object(discovery_module, "_probe_ssh", side_effect=fake_probe):
            found = scan_ssh_hosts()

        # Обе /24 просканированы, хосты не дублируются, результат отсортирован численно
        self.assertEqual(found, ["10.0.85.20", "192.168.1.50"])
        self.assertEqual(len(probed), 508)
        self.assertEqual(len({ip for ip, _, _ in probed}), 508)
        self.assertIn(("192.168.1.50", 22, 0.35), probed)
        self.assertIn(("10.0.85.20", 22, 0.35), probed)
        self.assertNotIn("192.168.1.0", {ip for ip, _, _ in probed})
        self.assertNotIn("192.168.1.255", {ip for ip, _, _ in probed})
        self.assertNotIn("10.0.85.0", {ip for ip, _, _ in probed})
        self.assertNotIn("10.0.85.255", {ip for ip, _, _ in probed})

    def test_auto_dedupes_same_subnet_candidates(self) -> None:
        probed: list[str] = []

        def fake_probe(ip: str, port: int, timeout: float) -> bool:
            probed.append(ip)
            return False

        with mock.patch.object(
            discovery_module,
            "local_ipv4_candidates",
            return_value=["192.168.1.9", "192.168.1.50", "10.0.85.1"],
        ), mock.patch.object(discovery_module, "_probe_ssh", side_effect=fake_probe):
            self.assertEqual(scan_ssh_hosts(), [])
        self.assertEqual(len(probed), 508)  # две уникальные /24, а не три
        self.assertEqual(len(set(probed)), 508)

    def test_auto_no_candidates_returns_empty(self) -> None:
        with mock.patch.object(
            discovery_module, "local_ipv4_candidates", return_value=[]
        ), mock.patch.object(discovery_module, "_probe_ssh") as probe:
            self.assertEqual(scan_ssh_hosts(), [])
        probe.assert_not_called()

    def test_auto_scenario_vpn_ports_open_but_no_ssh_banner(self) -> None:
        # Сценарий с реального ПК: LAN 192.168.1.9 + VPN 10.0.85.1; на VPN все
        # порты «открыты», но SSH-баннера нет → в результат не попадают.
        def fake_probe(ip: str, port: int, timeout: float) -> bool:
            return ip == "192.168.1.50"

        with mock.patch.object(
            discovery_module, "local_ipv4_candidates", return_value=["192.168.1.9", "10.0.85.1"]
        ), mock.patch.object(discovery_module, "_probe_ssh", side_effect=fake_probe):
            found = scan_ssh_hosts(timeout=0.35)
        self.assertEqual(found, ["192.168.1.50"])

    def test_explicit_subnet_mocked_probe(self) -> None:
        calls: list[tuple[str, int, float]] = []

        def fake_probe(ip: str, port: int, timeout: float) -> bool:
            calls.append((ip, port, timeout))
            return ip.endswith(".5")

        with mock.patch.object(
            discovery_module, "local_ipv4_candidates", side_effect=AssertionError("не должен вызываться")
        ), mock.patch.object(discovery_module, "_probe_ssh", side_effect=fake_probe):
            found = scan_ssh_hosts("192.168.9.0/29", port=2222, timeout=0.1, max_workers=2)
        self.assertEqual(found, ["192.168.9.5"])
        # /29 → 6 хостов (.1..6)
        self.assertEqual(len(calls), 6)
        self.assertTrue(all(port == 2222 and timeout == 0.1 for _, port, timeout in calls))

    def test_explicit_three_octet_subnet(self) -> None:
        with mock.patch.object(
            discovery_module, "_probe_ssh", side_effect=lambda ip, port, timeout: ip.endswith(".7")
        ):
            found = scan_ssh_hosts("192.168.77")
        self.assertEqual(found, ["192.168.77.7"])

    def test_explicit_subnet_checks_ssh_banner(self) -> None:
        # Для явно заданной подсети проверка баннера тоже обязательна:
        # все порты «открыты», но SSH-баннер есть только у 192.168.7.5.
        def socket_factory(*_args, **_kwargs):
            sock = mock.MagicMock()

            def connect_ex(addr):
                ip = addr[0]
                sock.recv.side_effect = None
                if ip == "192.168.7.5":
                    sock.recv.return_value = b"SSH-2.0-OpenSSH_10.4\r\n"
                else:
                    sock.recv.return_value = b"garbage-from-vpn-proxy\r\n"
                return 0  # «порт открыт» на всех хостах

            sock.connect_ex.side_effect = connect_ex
            return sock

        with mock.patch.object(discovery_module.socket, "socket", side_effect=socket_factory):
            found = scan_ssh_hosts("192.168.7.0/29")
        self.assertEqual(found, ["192.168.7.5"])

    def test_numeric_sort_of_results(self) -> None:
        open_hosts = {"192.168.1.2", "192.168.1.9", "192.168.1.10", "192.168.1.100"}
        with mock.patch.object(
            discovery_module, "_probe_ssh", side_effect=lambda ip, port, timeout: ip in open_hosts
        ):
            found = scan_ssh_hosts("192.168.1.0/24")
        self.assertEqual(found, ["192.168.1.2", "192.168.1.9", "192.168.1.10", "192.168.1.100"])

    def test_empty_subnet_string_is_auto(self) -> None:
        with mock.patch.object(
            discovery_module, "local_ipv4_candidates", return_value=[]
        ), mock.patch.object(discovery_module, "_probe_ssh") as probe:
            self.assertEqual(scan_ssh_hosts("   "), [])
        probe.assert_not_called()

    def test_scan_validation(self) -> None:
        with self.assertRaises(ValueError):
            scan_ssh_hosts("192.168.1", port=0)
        with self.assertRaises(ValueError):
            scan_ssh_hosts("192.168.1", port=70000)
        with self.assertRaises(ValueError):
            scan_ssh_hosts("192.168.1", port="abc")  # type: ignore[arg-type]
        with self.assertRaises(ValueError):
            scan_ssh_hosts("not-a-subnet")


if __name__ == "__main__":
    unittest.main()
