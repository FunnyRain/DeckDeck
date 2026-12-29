"""Unit-тесты core.network: ip/iw/nmcli/wireless/ping парсеры и NetworkInfo."""

from __future__ import annotations

import unittest

from steamdeck_manager.core import (
    CommandResult,
    DeckSSHError,
    NetInterface,
    NetworkInfo,
)
from steamdeck_manager.core.network import (
    NETWORK_INFO_SCRIPT,
    build_ping_command,
    parse_default_gateway,
    parse_ip_addr,
    parse_iw_dev,
    parse_network_info_output,
    parse_nmcli_wifi,
    parse_ping_output,
    parse_proc_wireless,
    validate_ping_host,
)
from steamdeck_manager.tests.fakes import RecordingSSH

IP_ADDR_SAMPLE = (
    "1: lo    inet 127.0.0.1/8 scope host lo\\       valid_lft forever preferred_lft forever\n"
    "2: wlan0    inet 192.168.1.50/24 brd 192.168.1.255 scope global dynamic noprefixroute wlan0\\       valid_lft 86000sec preferred_lft 86000sec\n"
    "3: docker0    inet 172.17.0.1/16 brd 172.17.255.255 scope global docker0\n"
    "4: eth0@if5    inet 10.0.0.5/8 brd 10.255.255.255 scope global eth0\n"
    "garbage line\n"
)

IW_SAMPLE = (
    "phy#0\n"
    "\tInterface wlan0\n"
    "\t\tifindex 4\n"
    "\t\twdev 0x1\n"
    "\t\taddr aa:bb:cc:dd:ee:ff\n"
    "\t\tssid My Home WiFi\n"
    "\t\ttype managed\n"
    "\t\tchannel 36 (5180 MHz), width: 80 MHz, center1: 5210 MHz\n"
    "\t\ttxpower 22.00 dBm\n"
)

NMCLI_SAMPLE = (
    "no:Neighbor:30:65 Mbit/s\n"
    "yes:DeckNet:88:433 Mbit/s\n"
    "no:Other:12:54 Mbit/s\n"
)

WIRELESS_SAMPLE = (
    "Inter-| sta-|   Quality        |   Discarded packets               | Missed |  WE\n"
    " face | link level noise |  nwid crypt frag retry misc | beacon | 22\n"
    " wlan0: 0000   78.  -45.  -256        0      0  0    0      0        0\n"
)

NETWORK_RAW = "\n".join(
    [
        "@@HOSTNAME@@steamdeck",
        "@@IPADDR_BEGIN@@",
        "2: wlan0    inet 192.168.1.50/24 brd 192.168.1.255 scope global dynamic noprefixroute wlan0\\       valid_lft 86000sec preferred_lft 86000sec",
        "@@IPADDR_END@@",
        "@@ROUTE_BEGIN@@",
        "default via 192.168.1.1 dev wlan0 proto dhcp src 192.168.1.50 metric 600",
        "192.168.1.0/24 dev wlan0 proto kernel scope link src 192.168.1.50 metric 600",
        "@@ROUTE_END@@",
        "@@IW_BEGIN@@",
        "phy#0",
        "\tInterface wlan0",
        "\t\taddr aa:bb:cc:dd:ee:ff",
        "\t\tssid DeckNet",
        "\t\ttype managed",
        "\t\tchannel 44 (5220 MHz), width: 80 MHz, center1: 5210 MHz",
        "\t\ttxpower 22.00 dBm",
        "@@IW_END@@",
        "@@NMCLI_BEGIN@@",
        "no:Neighbor:30:65 Mbit/s",
        "yes:DeckNet:88:433 Mbit/s",
        "@@NMCLI_END@@",
        "@@WIRELESS_BEGIN@@",
        "Inter-| sta-|   Quality        |   Discarded packets               | Missed |  WE",
        " face | link level noise |  nwid crypt frag retry misc | beacon | 22",
        " wlan0: 0000   78.  -45.  -256        0      0  0    0      0        0",
        "@@WIRELESS_END@@",
        "@@NETDEV@@lo|00:00:00:00:00:00|0",
        "@@NETDEV@@wlan0|aa:bb:cc:dd:ee:ff|1",
        "@@NETDEV@@eth0|11:22:33:44:55:66|0",
    ]
)

PING_OK = """PING 1.1.1.1 (1.1.1.1) 56(84) bytes of data.
64 bytes from 1.1.1.1: icmp_seq=1 ttl=57 time=12.3 ms
64 bytes from 1.1.1.1: icmp_seq=2 ttl=57 time=13.4 ms
64 bytes from 1.1.1.1: icmp_seq=3 ttl=57 time=14.5 ms

--- 1.1.1.1 ping statistics ---
3 packets transmitted, 3 received, 0% packet loss, time 2003ms
rtt min/avg/max/mdev = 12.300/13.400/14.500/0.900 ms
"""


class TestParseIpAddr(unittest.TestCase):
    def test_sample(self) -> None:
        interfaces = parse_ip_addr(IP_ADDR_SAMPLE)
        self.assertEqual([i.name for i in interfaces], ["wlan0", "docker0", "eth0"])
        wlan = interfaces[0]
        self.assertIsInstance(wlan, NetInterface)
        self.assertEqual(wlan.ipv4, "192.168.1.50")
        self.assertEqual(wlan.cidr, "192.168.1.50/24")
        self.assertEqual(wlan.mac, "")
        self.assertTrue(wlan.is_wireless)  # имя на "wl"

        docker = interfaces[1]
        self.assertEqual(docker.ipv4, "172.17.0.1")
        self.assertEqual(docker.cidr, "172.17.0.1/16")
        self.assertFalse(docker.is_wireless)

        eth = interfaces[2]
        self.assertEqual(eth.name, "eth0")  # @if5 отброшен
        self.assertEqual(eth.ipv4, "10.0.0.5")
        self.assertEqual(eth.cidr, "10.0.0.5/8")
        self.assertFalse(eth.is_wireless)

        # loopback (scope host) в выводе есть, но должен быть исключён
        self.assertNotIn("lo", [i.name for i in interfaces])

    def test_explicit_wireless_names(self) -> None:
        interfaces = parse_ip_addr(IP_ADDR_SAMPLE, wireless={"eth0"})
        by_name = {i.name: i for i in interfaces}
        self.assertTrue(by_name["eth0"].is_wireless)
        self.assertFalse(by_name["wlan0"].is_wireless)
        self.assertFalse(by_name["docker0"].is_wireless)

    def test_empty_and_garbage(self) -> None:
        self.assertEqual(parse_ip_addr(""), [])
        self.assertEqual(parse_ip_addr("garbage\n1: lo inet 127.0.0.1/8 scope host lo\n"), [])
        self.assertEqual(parse_ip_addr("2: wlan0 inet not-an-ip scope global\n"), [])
        self.assertEqual(parse_ip_addr("2: wlan0 inet 192.168.1.5 scope global\n"), [])


class TestParseIwDev(unittest.TestCase):
    def test_sample(self) -> None:
        info = parse_iw_dev(IW_SAMPLE)
        self.assertEqual(info["interface"], "wlan0")
        self.assertEqual(info["addr"], "aa:bb:cc:dd:ee:ff")
        self.assertEqual(info["ssid"], "My Home WiFi")
        self.assertEqual(info["channel"], "36")
        self.assertEqual(info["freq_mhz"], 5180)
        self.assertEqual(info["txpower_dbm"], 22.0)

    def test_24ghz_channel(self) -> None:
        info = parse_iw_dev(
            "\tInterface wlan0\n\t\tssid Home\n\t\tchannel 6 (2437 MHz), width: 20 MHz, center1: 2437 MHz\n\t\ttxpower 18.50 dBm\n"
        )
        self.assertEqual(info["channel"], "6")
        self.assertEqual(info["freq_mhz"], 2437)
        self.assertEqual(info["txpower_dbm"], 18.5)

    def test_multiple_interfaces_prefers_with_ssid(self) -> None:
        text = (
            "phy#0\n\tInterface wlan1\n\t\taddr 11:22:33:44:55:66\n\t\ttype managed\n"
            "phy#1\n\tInterface wlan0\n\t\taddr aa:bb:cc:dd:ee:ff\n\t\tssid Connected\n\t\tchannel 1 (2412 MHz)\n"
        )
        info = parse_iw_dev(text)
        self.assertEqual(info["interface"], "wlan0")
        self.assertEqual(info["ssid"], "Connected")
        self.assertEqual(info["freq_mhz"], 2412)

    def test_empty(self) -> None:
        info = parse_iw_dev("")
        self.assertEqual(info["interface"], "")
        self.assertEqual(info["ssid"], "")
        self.assertEqual(info["channel"], "")
        self.assertIsNone(info["freq_mhz"])
        self.assertIsNone(info["txpower_dbm"])


class TestParsersMisc(unittest.TestCase):
    def test_parse_default_gateway(self) -> None:
        self.assertEqual(
            parse_default_gateway(
                "default via 192.168.1.1 dev wlan0 proto dhcp src 192.168.1.50 metric 600\n"
                "192.168.1.0/24 dev wlan0 proto kernel scope link src 192.168.1.50\n"
            ),
            "192.168.1.1",
        )
        self.assertEqual(parse_default_gateway(""), "")
        self.assertEqual(parse_default_gateway("default dev ppp0 scope link\n"), "")
        self.assertEqual(parse_default_gateway("default via fe80::1 dev eth0\n"), "")
        self.assertEqual(
            parse_default_gateway("default via 10.0.0.1 dev eth0 metric 100\n"), "10.0.0.1"
        )

    def test_parse_nmcli_wifi(self) -> None:
        info = parse_nmcli_wifi(NMCLI_SAMPLE)
        self.assertTrue(info["active"])
        self.assertEqual(info["ssid"], "DeckNet")
        self.assertEqual(info["signal"], 88.0)
        self.assertEqual(info["rate"], "433 Mbit/s")

    def test_parse_nmcli_escapes_and_no_active(self) -> None:
        info = parse_nmcli_wifi(r"yes:My\:WiFi:72:130 Mbit/s" + "\n")
        self.assertTrue(info["active"])
        self.assertEqual(info["ssid"], "My:WiFi")
        self.assertEqual(info["signal"], 72.0)
        self.assertEqual(info["rate"], "130 Mbit/s")

        info = parse_nmcli_wifi(r"yes:Home\\Net:70:54 Mbit/s" + "\n")
        self.assertEqual(info["ssid"], "Home\\Net")

        info = parse_nmcli_wifi("no:Neighbor:30:65 Mbit/s\n")
        self.assertFalse(info["active"])
        self.assertEqual(info["ssid"], "")
        self.assertIsNone(info["signal"])
        self.assertEqual(info["rate"], "")

        info = parse_nmcli_wifi("")
        self.assertFalse(info["active"])
        self.assertEqual(info["ssid"], "")

    def test_parse_proc_wireless(self) -> None:
        self.assertEqual(parse_proc_wireless(WIRELESS_SAMPLE), (78.0, -45.0))
        self.assertEqual(
            parse_proc_wireless(" wlan1: 0000   30.  -80.  -256 0 0 0 0 0 0 0\n wlan0: 0000   64.  -52.  -256 0 0 0 0 0 0 0\n"),
            (64.0, -52.0),
        )
        self.assertEqual(
            parse_proc_wireless(" wlan0: 0000   0.  -256.  -256 0 0 0 0 0 0 0\n"),
            (0.0, None),
        )
        self.assertEqual(
            parse_proc_wireless(" wlan0: 0000   150.  -30.  -256 0 0 0 0 0 0 0\n"),
            (100.0, -30.0),
        )
        self.assertEqual(
            parse_proc_wireless(" wlan1: 0000   45.  -60.  -256 0 0 0 0 0 0 0\n"),
            (45.0, -60.0),
        )
        self.assertEqual(parse_proc_wireless(""), (None, None))
        self.assertEqual(parse_proc_wireless("Inter-| sta-|\n face | link\n"), (None, None))


class TestParseNetworkInfo(unittest.TestCase):
    def test_full_raw(self) -> None:
        info = parse_network_info_output(NETWORK_RAW)
        self.assertEqual(info["hostname"], "steamdeck")
        self.assertEqual(len(info["interfaces"]), 1)
        iface = info["interfaces"][0]
        self.assertEqual(iface.name, "wlan0")
        self.assertEqual(iface.ipv4, "192.168.1.50")
        self.assertEqual(iface.cidr, "192.168.1.50/24")
        self.assertEqual(iface.mac, "aa:bb:cc:dd:ee:ff")
        self.assertTrue(iface.is_wireless)

        self.assertEqual(info["gateway"], "192.168.1.1")
        self.assertEqual(info["ssid"], "DeckNet")
        self.assertEqual(info["wifi_signal_percent"], 88.0)   # nmcli активной сети
        self.assertEqual(info["wifi_signal_dbm"], -45.0)      # /proc/net/wireless
        self.assertEqual(info["wifi_rate"], "433 Mbit/s")
        self.assertEqual(info["wifi_channel"], "44")
        self.assertEqual(info["wifi_freq_mhz"], 5220)
        self.assertEqual(info["wifi_txpower_dbm"], 22.0)
        self.assertEqual(info["mac"], "aa:bb:cc:dd:ee:ff")
        self.assertEqual(
            set(info.keys()),
            {
                "hostname",
                "interfaces",
                "gateway",
                "ssid",
                "wifi_signal_percent",
                "wifi_signal_dbm",
                "wifi_rate",
                "wifi_channel",
                "wifi_freq_mhz",
                "wifi_txpower_dbm",
                "mac",
            },
        )

    def test_ethernet_only_no_wifi(self) -> None:
        raw = "\n".join(
            [
                "@@HOSTNAME@@steamdeck",
                "@@IPADDR_BEGIN@@",
                "2: eth0    inet 10.0.0.5/24 brd 10.0.0.255 scope global eth0",
                "@@IPADDR_END@@",
                "@@ROUTE_BEGIN@@",
                "default via 10.0.0.1 dev eth0 proto dhcp src 10.0.0.5 metric 100",
                "@@ROUTE_END@@",
                "@@IW_BEGIN@@",
                "@@IW_END@@",
                "@@NMCLI_BEGIN@@",
                "@@NMCLI_END@@",
                "@@WIRELESS_BEGIN@@",
                "@@WIRELESS_END@@",
                "@@NETDEV@@eth0|11:22:33:44:55:66|0",
                "@@NETDEV@@wlan0|aa:bb:cc:dd:ee:ff|1",
            ]
        )
        info = parse_network_info_output(raw)
        self.assertEqual(info["hostname"], "steamdeck")
        self.assertEqual(len(info["interfaces"]), 1)
        self.assertEqual(info["interfaces"][0].name, "eth0")
        self.assertFalse(info["interfaces"][0].is_wireless)
        self.assertEqual(info["interfaces"][0].mac, "11:22:33:44:55:66")
        self.assertEqual(info["gateway"], "10.0.0.1")
        self.assertEqual(info["ssid"], "")
        self.assertIsNone(info["wifi_signal_percent"])
        self.assertIsNone(info["wifi_signal_dbm"])
        self.assertEqual(info["wifi_rate"], "")
        self.assertEqual(info["wifi_channel"], "")
        self.assertIsNone(info["wifi_freq_mhz"])
        self.assertIsNone(info["wifi_txpower_dbm"])
        # Верхнеуровневый mac (карточка Wi-Fi) — адрес wlan0, если он есть
        self.assertEqual(info["mac"], "aa:bb:cc:dd:ee:ff")

    def test_mac_falls_back_to_primary_interface_when_no_wlan0(self) -> None:
        raw = "\n".join(
            [
                "@@IPADDR_BEGIN@@",
                "2: eth0    inet 10.0.0.5/24 brd 10.0.0.255 scope global eth0",
                "@@IPADDR_END@@",
                "@@ROUTE_BEGIN@@",
                "default via 10.0.0.1 dev eth0 proto dhcp src 10.0.0.5 metric 100",
                "@@ROUTE_END@@",
                "@@NETDEV@@eth0|11:22:33:44:55:66|0",
                "@@NETDEV@@docker0|02:42:ac:11:00:01|0",
            ]
        )
        info = parse_network_info_output(raw)
        self.assertEqual(info["mac"], "11:22:33:44:55:66")
        self.assertEqual(len(info["interfaces"]), 1)
        self.assertEqual(info["interfaces"][0].mac, "11:22:33:44:55:66")

    def test_nmcli_unavailable_falls_back_to_proc_wireless(self) -> None:
        raw = "\n".join(
            [
                "@@IPADDR_BEGIN@@",
                "2: wlan0    inet 192.168.1.50/24 brd 192.168.1.255 scope global wlan0",
                "@@IPADDR_END@@",
                "@@NMCLI_BEGIN@@",
                "@@NMCLI_END@@",
                "@@IW_BEGIN@@",
                "\tInterface wlan0",
                "\t\tssid FallbackNet",
                "\t\tchannel 6 (2437 MHz), width: 20 MHz, center1: 2437 MHz",
                "@@IW_END@@",
                "@@WIRELESS_BEGIN@@",
                " wlan0: 0000   61.  -55.  -256 0 0 0 0 0 0 0",
                "@@WIRELESS_END@@",
                "@@NETDEV@@wlan0|aa:bb:cc:dd:ee:ff|1",
            ]
        )
        info = parse_network_info_output(raw)
        self.assertEqual(info["ssid"], "FallbackNet")
        self.assertEqual(info["wifi_signal_percent"], 61.0)
        self.assertEqual(info["wifi_signal_dbm"], -55.0)
        self.assertEqual(info["wifi_rate"], "")
        self.assertEqual(info["wifi_channel"], "6")
        self.assertEqual(info["wifi_freq_mhz"], 2437)
        self.assertEqual(info["mac"], "aa:bb:cc:dd:ee:ff")

    def test_empty_raw_defaults(self) -> None:
        info = parse_network_info_output("")
        self.assertEqual(info["hostname"], "")
        self.assertEqual(info["interfaces"], [])
        self.assertEqual(info["gateway"], "")
        self.assertEqual(info["ssid"], "")
        self.assertIsNone(info["wifi_signal_percent"])
        self.assertIsNone(info["wifi_signal_dbm"])
        self.assertEqual(info["wifi_rate"], "")
        self.assertEqual(info["wifi_channel"], "")
        self.assertIsNone(info["wifi_freq_mhz"])
        self.assertIsNone(info["wifi_txpower_dbm"])
        self.assertEqual(info["mac"], "")


class TestPing(unittest.TestCase):
    def test_validate_host(self) -> None:
        for good in ("1.1.1.1", "steamdeck.local", "fe80::1", "my-host", " 192.168.1.50 "):
            with self.subTest(good=good):
                self.assertEqual(validate_ping_host(good), good.strip())
        for bad in ("", "   ", "-c", "-c 1.1.1.1", "1.1.1.1; ls", "a b", "a|b", "host&&ls", "a..b", "x" * 254, None):
            with self.subTest(bad=bad):
                with self.assertRaises(DeckSSHError):
                    validate_ping_host(bad)  # type: ignore[arg-type]

    def test_build_ping_command(self) -> None:
        self.assertEqual(build_ping_command("1.1.1.1", 3, 2.0), "ping -n -c 3 -W 2 1.1.1.1")
        self.assertEqual(build_ping_command("steamdeck.local", 4, 1.0), "ping -n -c 4 -W 1 steamdeck.local")
        self.assertEqual(build_ping_command("1.1.1.1", 0, 0.2), "ping -n -c 1 -W 1 1.1.1.1")
        with self.assertRaises(DeckSSHError):
            build_ping_command("-c 1", 3, 2.0)

    def test_parse_ping_ok(self) -> None:
        result = parse_ping_output(PING_OK)
        self.assertEqual(result["host"], "1.1.1.1")
        self.assertEqual(result["transmitted"], 3)
        self.assertEqual(result["received"], 3)
        self.assertEqual(result["loss_percent"], 0.0)
        self.assertEqual(result["min_ms"], 12.3)
        self.assertEqual(result["avg_ms"], 13.4)
        self.assertEqual(result["max_ms"], 14.5)
        self.assertEqual(result["error"], "")

    def test_parse_ping_partial_loss(self) -> None:
        text = (
            "PING 10.0.0.1 (10.0.0.1) 56(84) bytes of data.\n"
            "--- 10.0.0.1 ping statistics ---\n"
            "4 packets transmitted, 3 received, +1 errors, 25% packet loss, time 3005ms\n"
            "rtt min/avg/max/mdev = 1.000/2.000/3.000/0.500 ms\n"
        )
        result = parse_ping_output(text)
        self.assertEqual(result["transmitted"], 4)
        self.assertEqual(result["received"], 3)
        self.assertEqual(result["loss_percent"], 25.0)
        self.assertEqual(result["min_ms"], 1.0)
        self.assertEqual(result["avg_ms"], 2.0)
        self.assertEqual(result["max_ms"], 3.0)
        self.assertEqual(result["error"], "")

    def test_parse_ping_fractional_loss(self) -> None:
        text = (
            "3 packets transmitted, 2 received, 33.3333% packet loss, time 2003ms\n"
            "rtt min/avg/max/mdev = 10.1/11.2/12.3/0.4 ms\n"
        )
        result = parse_ping_output(text)
        self.assertAlmostEqual(result["loss_percent"], 33.3333)
        self.assertEqual(result["error"], "")

    def test_parse_ping_total_loss(self) -> None:
        text = (
            "PING 192.168.1.99 (192.168.1.99) 56(84) bytes of data.\n"
            "From 192.168.1.1 icmp_seq=1 Destination Host Unreachable\n"
            "--- 192.168.1.99 ping statistics ---\n"
            "3 packets transmitted, 0 received, +3 errors, 100% packet loss, time 2040ms\n"
        )
        result = parse_ping_output(text)
        self.assertEqual(result["transmitted"], 3)
        self.assertEqual(result["received"], 0)
        self.assertEqual(result["loss_percent"], 100.0)
        self.assertIsNone(result["min_ms"])
        self.assertIsNone(result["avg_ms"])
        self.assertIsNone(result["max_ms"])
        self.assertIn("недоступен", result["error"])

        silent = parse_ping_output(
            "--- 10.9.9.9 ping statistics ---\n3 packets transmitted, 0 received, 100% packet loss, time 2040ms\n"
        )
        self.assertEqual(silent["error"], "Нет ответа (100% потерь пакетов)")
        self.assertEqual(silent["loss_percent"], 100.0)

    def test_parse_ping_dns_error(self) -> None:
        result = parse_ping_output("ping: badhost.invalid: Name or service not known\n")
        self.assertEqual(result["transmitted"], 0)
        self.assertEqual(result["received"], 0)
        self.assertEqual(result["loss_percent"], 100.0)
        self.assertIn("Name or service not known", result["error"])
        self.assertIsNone(result["avg_ms"])

        empty = parse_ping_output("")
        self.assertEqual(empty["loss_percent"], 100.0)
        self.assertNotEqual(empty["error"], "")

    def test_parse_ping_without_loss_percent_uses_counts(self) -> None:
        text = "2 packets transmitted, 1 received, time 1000ms\n"
        result = parse_ping_output(text)
        self.assertEqual(result["loss_percent"], 50.0)
        self.assertEqual(result["error"], "")


class TestNetworkInfoClass(unittest.TestCase):
    def test_get_info(self) -> None:
        ssh = RecordingSSH([CommandResult("", NETWORK_RAW, "", 0)])
        info = NetworkInfo(ssh).get_info()  # type: ignore[arg-type]
        self.assertEqual(info["ssid"], "DeckNet")
        self.assertEqual(ssh.calls, [NETWORK_INFO_SCRIPT])
        self.assertEqual(ssh.commands[0][1], 20.0)
        for needle in ("ip -4 -o addr show scope global", "ip route show default", "iw dev", "nmcli -t -f active,ssid,signal,rate dev wifi", "/proc/net/wireless", "/sys/class/net/*", "uname -n"):
            self.assertIn(needle, NETWORK_INFO_SCRIPT)

    def test_ping_ok(self) -> None:
        ssh = RecordingSSH([CommandResult("", PING_OK, "", 0)])
        result = NetworkInfo(ssh).ping("1.1.1.1", count=3, timeout_sec=2.0)  # type: ignore[arg-type]
        self.assertEqual(result["host"], "1.1.1.1")
        self.assertEqual(result["received"], 3)
        self.assertEqual(result["loss_percent"], 0.0)
        self.assertEqual(result["avg_ms"], 13.4)
        self.assertEqual(result["error"], "")
        self.assertEqual(ssh.calls, ["ping -n -c 3 -W 2 1.1.1.1"])
        self.assertEqual(ssh.commands[0][1], 15.5)  # 3 * (2 + 1.5) + 5

    def test_ping_dns_error_from_stderr(self) -> None:
        ssh = RecordingSSH(
            [CommandResult("ping -n -c 3 -W 2 badhost.invalid", "", "ping: badhost.invalid: Name or service not known", 2)]
        )
        result = NetworkInfo(ssh).ping("badhost.invalid")  # type: ignore[arg-type]
        self.assertEqual(result["host"], "badhost.invalid")
        self.assertEqual(result["transmitted"], 0)
        self.assertEqual(result["received"], 0)
        self.assertEqual(result["loss_percent"], 100.0)
        self.assertIn("Name or service not known", result["error"])

    def test_ping_connection_error_returns_result(self) -> None:
        ssh = RecordingSSH([DeckSSHError("соединение потеряно")])
        result = NetworkInfo(ssh).ping("1.1.1.1", count=4, timeout_sec=1.0)  # type: ignore[arg-type]
        self.assertEqual(result["host"], "1.1.1.1")
        self.assertEqual(result["transmitted"], 4)
        self.assertEqual(result["received"], 0)
        self.assertEqual(result["loss_percent"], 100.0)
        self.assertIsNone(result["avg_ms"])
        self.assertIn("соединение потеряно", result["error"])

    def test_ping_invalid_host_raises_without_exec(self) -> None:
        ssh = RecordingSSH()
        with self.assertRaises(DeckSSHError):
            NetworkInfo(ssh).ping("1.1.1.1; reboot")  # type: ignore[arg-type]
        self.assertEqual(ssh.commands, [])


if __name__ == "__main__":
    unittest.main()
