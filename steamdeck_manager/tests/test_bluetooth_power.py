"""Unit-тесты core.bluetooth (обёртка bluetoothctl) и core.power_info (sysfs питание)."""

from __future__ import annotations

import unittest

from steamdeck_manager.core import CommandResult, DeckSSHError
from steamdeck_manager.core import bluetooth as bt
from steamdeck_manager.core import power_info as pi
from steamdeck_manager.core.deck_ops import REMOTE_ENV_PREFIX
from steamdeck_manager.tests.fakes import RecordingSSH


# ===========================================================================
# bluetooth: образцы вывода bluetoothctl
# ===========================================================================

SHOW_SAMPLE = (
    "Controller 00:1A:7D:DA:71:13 steamdeck\r\n"
    "\tName: steamdeck\r\n"
    "\tAlias: steamdeck\r\n"
    "\tClass: 0x00000000\r\n"
    "\tPowered: yes\r\n"
    "\tDiscoverable: no\r\n"
    "\tDiscovering: no\r\n"
    "\tPairable: yes\r\n"
)

SHOW_OFF_SAMPLE = (
    "Controller 00:1A:7D:DA:71:13 deck\n"
    "\tName: deck\n"
    "\tPowered: no\n"
    "\tDiscovering: no\n"
)

DEVICES_OUTPUT = "\n".join([
    "@@DEVICES@@",
    "Device AA:BB:CC:DD:EE:01 Xbox Wireless Controller",
    "Device AA:BB:CC:DD:EE:02",
    "Device AA:BB:CC:DD:EE:03 Keychron K3",
    "@@PAIRED@@",
    "Device AA:BB:CC:DD:EE:01 Xbox Wireless Controller",
    "Device AA:BB:CC:DD:EE:02",
    "@@CONNECTED@@",
    "Device AA:BB:CC:DD:EE:01 Xbox Wireless Controller",
])

ANSI_DEVICES = (
    "\x1b[0;94m[bluetooth]\x1b[0m# Device AA:BB:CC:DD:EE:0A \x1b[1mHeadphones\x1b[0m\r\n"
    "Device AA:BB:CC:DD:EE:0B Mouse\r"
    "Device AA:BB:CC:DD:EE:0A Headphones\n"
)

SCAN_OUTPUT = "\n".join([
    "[NEW] Device AA:BB:CC:DD:EE:10 Phone",
    "[CHG] Device AA:BB:CC:DD:EE:10 RSSI: -45",
    "[CHG] Device AA:BB:CC:DD:EE:10 Name: My Phone",
    "[CHG] Device AA:BB:CC:DD:EE:11 Alias: Watch",
    "[NEW] Device AA:BB:CC:DD:EE:13 Earbuds",
    "[DEL] Device AA:BB:CC:DD:EE:14 Old Device",
])

INFO_SAMPLE = (
    "Device AA:BB:CC:DD:EE:01 Xbox Wireless Controller\n"
    "\tName: Xbox Wireless Controller\n"
    "\tAlias: Xbox\n"
    "\tPaired: yes\n"
    "\tTrusted: yes\n"
    "\tConnected: yes\n"
    "\tRSSI: -50\n"
)


class TestBluetoothPure(unittest.TestCase):
    def test_normalize_mac_and_strip_ansi(self) -> None:
        self.assertEqual(bt.normalize_mac("aa:bb:cc:dd:ee:ff"), "AA:BB:CC:DD:EE:FF")
        self.assertEqual(bt.normalize_mac(" aa-bb-cc-dd-ee-ff "), "AA:BB:CC:DD:EE:FF")
        for bad in ("", "AA:BB", "AA:BB:CC:DD:EE", "AA:BB:CC:DD:EE:GG", "AA:BB:CC:DD:EE:FF; rm -rf /", None):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    bt.normalize_mac(bad)

        cleaned = bt.strip_ansi("\x1b[0;94m[bluetooth]\x1b[0m# ok\r\nline2\rline3\x01\x02")
        self.assertEqual(cleaned, "ok\nline2\nline3")
        self.assertNotIn("\x1b", cleaned)
        self.assertNotIn("\r", cleaned)

        self.assertIs(bt.parse_yes_no("yes"), True)
        self.assertIs(bt.parse_yes_no("no"), False)
        self.assertIs(bt.parse_yes_no("1"), True)
        self.assertIs(bt.parse_yes_no("0"), False)
        self.assertIsNone(bt.parse_yes_no("maybe"))
        self.assertIsNone(bt.parse_yes_no(""))

    def test_parse_show(self) -> None:
        controller = bt.parse_bluetoothctl_show(SHOW_SAMPLE)
        self.assertIsInstance(controller, bt.BtController)
        self.assertEqual(controller.address, "00:1A:7D:DA:71:13")
        self.assertEqual(controller.name, "steamdeck")
        self.assertTrue(controller.powered)
        self.assertFalse(controller.discoverable)
        self.assertFalse(controller.discovering)
        self.assertTrue(controller.pairable)
        self.assertTrue(controller.available)

        off = bt.parse_bluetoothctl_show(SHOW_OFF_SAMPLE)
        self.assertTrue(off.available)
        self.assertFalse(off.powered)
        self.assertEqual(off.alias, "")

        none = bt.parse_bluetoothctl_show("No default controller available\n")
        self.assertFalse(none.available)
        self.assertFalse(none.powered)

    def test_parse_devices_plain_and_markers(self) -> None:
        plain = bt.parse_bluetoothctl_devices(ANSI_DEVICES)
        self.assertEqual([d.mac for d in plain], ["AA:BB:CC:DD:EE:0A", "AA:BB:CC:DD:EE:0B"])
        self.assertEqual(plain[0].name, "Headphones")
        self.assertEqual(plain[0].display_name, "Headphones")
        self.assertFalse(plain[0].paired)
        self.assertFalse(plain[0].connected)
        self.assertEqual(plain[1].name, "Mouse")

        self.assertEqual(
            [d.mac for d in bt.parse_bluetoothctl_devices("Device AA:BB:CC:DD:EE:FF Mi Band\n")],
            ["AA:BB:CC:DD:EE:FF"],
        )

        devices = bt.parse_bluetoothctl_devices_output(DEVICES_OUTPUT)
        self.assertEqual(
            [d.mac for d in devices],
            ["AA:BB:CC:DD:EE:01", "AA:BB:CC:DD:EE:02", "AA:BB:CC:DD:EE:03"],
        )
        xbox, unnamed, keyboard = devices
        self.assertEqual(xbox.name, "Xbox Wireless Controller")
        self.assertTrue(xbox.paired)
        self.assertTrue(xbox.connected)
        self.assertEqual(keyboard.name, "Keychron K3")
        self.assertFalse(keyboard.paired)
        self.assertFalse(keyboard.connected)
        self.assertEqual(unnamed.name, "")
        self.assertEqual(unnamed.display_name, unnamed.mac)
        self.assertTrue(unnamed.paired)
        self.assertFalse(unnamed.connected)

        # Без маркеров работает как обычный список устройств.
        self.assertEqual(len(bt.parse_bluetoothctl_devices_output("Device AA:BB:CC:DD:EE:01 A\n")), 1)
        self.assertEqual(bt.parse_bluetoothctl_devices_output(""), [])

    def test_parse_info_and_scan(self) -> None:
        info = bt.parse_bluetoothctl_info(INFO_SAMPLE)
        self.assertEqual(info.mac, "AA:BB:CC:DD:EE:01")
        self.assertEqual(info.name, "Xbox Wireless Controller")
        self.assertEqual(info.alias, "Xbox")
        self.assertTrue(info.paired)
        self.assertTrue(info.trusted)
        self.assertTrue(info.connected)
        self.assertEqual(info.display_name, "Xbox Wireless Controller")

        scanned = bt.parse_scan_output(SCAN_OUTPUT)
        self.assertEqual(
            [d.mac for d in scanned],
            ["AA:BB:CC:DD:EE:10", "AA:BB:CC:DD:EE:11", "AA:BB:CC:DD:EE:13"],
        )
        self.assertEqual(scanned[0].name, "My Phone")
        self.assertEqual(scanned[1].alias, "Watch")
        self.assertEqual(scanned[1].display_name, "Watch")
        self.assertEqual(scanned[2].name, "Earbuds")

    def test_merge_devices(self) -> None:
        known = bt.parse_bluetoothctl_devices_output(DEVICES_OUTPUT)
        extra = bt.parse_scan_output(SCAN_OUTPUT)
        merged = bt.merge_devices(known, extra)
        by_mac = {d.mac: d for d in merged}
        self.assertEqual(len(merged), 6)
        self.assertTrue(by_mac["AA:BB:CC:DD:EE:01"].connected)
        self.assertTrue(by_mac["AA:BB:CC:DD:EE:10"].name == "My Phone")
        self.assertFalse(by_mac["AA:BB:CC:DD:EE:10"].paired)
        # Повторное слияние не дублирует MAC.
        again = bt.merge_devices(merged, known)
        self.assertEqual(len(again), 6)

    def test_command_builders(self) -> None:
        self.assertTrue(bt.build_show_command().startswith(REMOTE_ENV_PREFIX))
        self.assertTrue(bt.build_show_command().endswith("bluetoothctl show"))
        self.assertTrue(bt.build_power_command(True).endswith("bluetoothctl power on"))
        self.assertTrue(bt.build_power_command(False).endswith("bluetoothctl power off"))

        devices_cmd = bt.build_devices_command()
        self.assertTrue(devices_cmd.startswith(REMOTE_ENV_PREFIX))
        for needle in ("@@DEVICES@@", "@@PAIRED@@", "@@CONNECTED@@", "bluetoothctl devices", "devices Paired", "devices Connected"):
            self.assertIn(needle, devices_cmd)
        self.assertEqual(
            bt.build_devices_command(paired_only=True),
            f"{REMOTE_ENV_PREFIX}bluetoothctl devices Paired",
        )

        self.assertTrue(bt.build_scan_command().endswith("bluetoothctl --timeout 8 scan on"))
        self.assertIn("--timeout 4 scan on", bt.build_scan_command(4))
        self.assertIn("--timeout 5.5 scan on", bt.build_scan_command(5.5))
        for bad in (0, 0.5, 61, "abc", True, None):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    bt.build_scan_command(bad)  # type: ignore[arg-type]
        self.assertTrue(bt.build_scan_off_command().endswith("bluetoothctl scan off"))

        self.assertTrue(bt.build_connect_command("aa:bb:cc:dd:ee:ff").endswith("bluetoothctl connect AA:BB:CC:DD:EE:FF"))
        self.assertTrue(bt.build_disconnect_command("aa-bb-cc-dd-ee-ff").endswith("bluetoothctl disconnect AA:BB:CC:DD:EE:FF"))
        self.assertTrue(bt.build_remove_command("AA:BB:CC:DD:EE:FF").endswith("bluetoothctl remove AA:BB:CC:DD:EE:FF"))
        self.assertTrue(bt.build_info_command("AA:BB:CC:DD:EE:FF").endswith("bluetoothctl info AA:BB:CC:DD:EE:FF"))
        with self.assertRaises(ValueError):
            bt.build_connect_command("not-a-mac")
        with self.assertRaises(ValueError):
            bt.build_remove_command("AA:BB:CC:DD:EE:FF; reboot")


class TestBluetoothRemote(unittest.TestCase):
    def test_fetch_controller_and_devices(self) -> None:
        ssh = RecordingSSH([
            CommandResult("", SHOW_SAMPLE, "", 0),
            CommandResult("", DEVICES_OUTPUT, "", 0),
        ])
        controller = bt.fetch_controller(ssh)
        self.assertTrue(controller.available and controller.powered)
        self.assertIn("bluetoothctl show", ssh.calls[0])
        self.assertEqual(ssh.commands[0][1], 10.0)
        devices = bt.fetch_devices(ssh)
        self.assertEqual(len(devices), 3)
        self.assertTrue(devices[0].connected)
        self.assertIn("@@CONNECTED@@", ssh.calls[1])

        # Нет контроллера / команда не удалась — без исключения.
        no_ctrl = RecordingSSH([CommandResult("", "", "No default controller available", 1)])
        self.assertFalse(bt.fetch_controller(no_ctrl).available)
        no_dev = RecordingSSH([CommandResult("", "", "No default controller available", 1)])
        self.assertEqual(bt.fetch_devices(no_dev), [])

        with self.assertRaises(DeckSSHError):
            bt.fetch_controller(RecordingSSH([DeckSSHError("связь потеряна")]))

    def test_power(self) -> None:
        ssh = RecordingSSH([
            CommandResult("", "Changing power on succeeded\n", "", 0),
            CommandResult("", "Changing power off succeeded\n", "", 0),
        ])
        bt.set_power(ssh, True)
        bt.power_off(ssh)
        self.assertTrue(ssh.calls[0].endswith("bluetoothctl power on"))
        self.assertTrue(ssh.calls[1].endswith("bluetoothctl power off"))

        bt.power_on(RecordingSSH([CommandResult("", "", "", 0)]))

        failed = RecordingSSH([CommandResult("", "Failed to set power on: org.bluez.Error.Blocked\n", "", 0)])
        with self.assertRaises(DeckSSHError) as ctx:
            bt.power_on(failed)
        message = str(ctx.exception)
        self.assertIn("Bluetooth", message)
        self.assertIn("Failed to set power on", message)

        nonzero = RecordingSSH([CommandResult("", "", "No default controller available", 1)])
        with self.assertRaises(DeckSSHError):
            bt.power_off(nonzero)

    def test_scan_merges_devices_and_handles_errors(self) -> None:
        ssh = RecordingSSH([
            CommandResult("", SCAN_OUTPUT, "", 0),
            CommandResult("", DEVICES_OUTPUT, "", 0),
        ])
        devices = bt.scan(ssh, 4)
        self.assertEqual(len(ssh.calls), 2)
        self.assertTrue(ssh.calls[0].endswith("bluetoothctl --timeout 4 scan on"))
        self.assertEqual(ssh.commands[0][1], 14.0)
        self.assertIn("@@DEVICES@@", ssh.calls[1])
        by_mac = {d.mac: d for d in devices}
        self.assertEqual(len(devices), 6)
        self.assertTrue(by_mac["AA:BB:CC:DD:EE:01"].connected)
        self.assertEqual(by_mac["AA:BB:CC:DD:EE:10"].name, "My Phone")

        # Сканирование по умолчанию — 8 секунд, таймаут SSH 18 с.
        ssh_def = RecordingSSH([
            CommandResult("", "", "", 0),
            CommandResult("", DEVICES_OUTPUT, "", 0),
        ])
        bt.scan(ssh_def)
        self.assertIn("--timeout 8 scan on", ssh_def.calls[0])
        self.assertEqual(ssh_def.commands[0][1], 18.0)

        # Некорректный таймаут — ValueError до SSH.
        untouched = RecordingSSH()
        with self.assertRaises(ValueError):
            bt.scan(untouched, 0)
        self.assertEqual(untouched.calls, [])

        # Нет контроллера — DeckSSHError, второй вызов не делается.
        no_ctrl = RecordingSSH([CommandResult("", "", "No default controller available", 1)])
        with self.assertRaises(DeckSSHError) as ctx:
            bt.scan(no_ctrl)
        self.assertIn("No default controller", str(ctx.exception))
        self.assertEqual(len(no_ctrl.calls), 1)

        # Уже идёт сканирование — не ошибка, список берётся из devices.
        in_progress = RecordingSSH([
            CommandResult("", "Failed to start discovery: org.bluez.Error.InProgress\n", "", 0),
            CommandResult("", DEVICES_OUTPUT, "", 0),
        ])
        found = bt.scan(in_progress)
        self.assertEqual(len(found), 3)

    def test_scan_off_connect_disconnect_remove(self) -> None:
        ssh = RecordingSSH([
            CommandResult("", "Discovery stopped\n", "", 0),
            CommandResult("", "Attempting to connect to AA:BB:CC:DD:EE:01\nConnection successful\n", "", 0),
            CommandResult("", "Attempting to disconnect from AA:BB:CC:DD:EE:01\nSuccessful disconnected\n", "", 0),
            CommandResult("", "Device AA:BB:CC:DD:EE:01 removed\n", "", 0),
        ])
        bt.scan_off(ssh)
        bt.connect_device(ssh, "aa:bb:cc:dd:ee:01")
        bt.disconnect_device(ssh, "AA:BB:CC:DD:EE:01")
        bt.remove_device(ssh, "aa-bb-cc-dd-ee-01")
        self.assertTrue(ssh.calls[0].endswith("bluetoothctl scan off"))
        self.assertTrue(ssh.calls[1].endswith("bluetoothctl connect AA:BB:CC:DD:EE:01"))
        self.assertTrue(ssh.calls[2].endswith("bluetoothctl disconnect AA:BB:CC:DD:EE:01"))
        self.assertTrue(ssh.calls[3].endswith("bluetoothctl remove AA:BB:CC:DD:EE:01"))
        self.assertEqual(ssh.commands[1][1], 15.0)

        # Ошибка bluetoothctl с кодом 0 («Failed to …») → DeckSSHError.
        fail_connect = RecordingSSH([
            CommandResult("", "Failed to connect: org.bluez.Error.Failed\n", "", 0)
        ])
        with self.assertRaises(DeckSSHError) as ctx:
            bt.connect_device(fail_connect, "AA:BB:CC:DD:EE:09")
        self.assertIn("подключиться", str(ctx.exception))
        self.assertIn("Failed to connect", str(ctx.exception))

        fail_disconnect = RecordingSSH([
            CommandResult("", "Device AA:BB:CC:DD:EE:09 not available\n", "", 0)
        ])
        with self.assertRaises(DeckSSHError):
            bt.disconnect_device(fail_disconnect, "AA:BB:CC:DD:EE:09")

        fail_remove = RecordingSSH([CommandResult("", "", "No default controller available", 1)])
        with self.assertRaises(DeckSSHError):
            bt.remove_device(fail_remove, "AA:BB:CC:DD:EE:09")

        before = len(ssh.calls)
        for func in (bt.connect_device, bt.disconnect_device, bt.remove_device):
            with self.assertRaises(ValueError):
                func(ssh, "bad-mac")
        self.assertEqual(len(ssh.calls), before)


# ===========================================================================
# power_info: образцы вывода sysfs
# ===========================================================================

POWER_DISCHARGING = "\n".join([
    "@@PSU@@ADP1",
    "type=Mains",
    "online=0",
    "model_name=ADP1",
    "@@PSU@@BAT1",
    "type=Battery",
    "status=Discharging",
    "capacity=80",
    "voltage_now=7600000",
    "current_now=-1000000",
    "power_now=0",
    "energy_now=30400000",
    "energy_full=40000000",
    "charge_now=4000000",
    "charge_full=5000000",
])

POWER_CHARGING_PD = "\n".join([
    "@@PSU@@ucsi-source-psy-USBC000:001",
    "type=USB",
    "online=1",
    "usb_type=USB_PD",
    "voltage_now=20000000",
    "current_now=1500000",
    "@@PSU@@BAT1",
    "type=Battery",
    "status=Charging",
    "capacity=50",
    "voltage_now=8400000",
    "current_now=1500000",
    "power_now=12600000",
    "energy_now=20000000",
    "energy_full=40000000",
])


class TestPowerInfo(unittest.TestCase):
    def test_build_command(self) -> None:
        cmd = pi.build_power_info_command()
        self.assertIn(pi.POWER_SUPPLY_DIR, cmd)
        self.assertIn("@@PSU@@", cmd)
        for field in ("type", "online", "status", "capacity", "voltage_now", "current_now", "power_now", "energy_now", "energy_full", "usb_type"):
            self.assertIn(field, cmd)
        self.assertNotIn("max_brightness", cmd)
        self.assertNotIn("sudo", cmd)

    def test_parse_discharging(self) -> None:
        info = pi.parse_power_info_output(POWER_DISCHARGING)
        self.assertEqual(len(info.supplies), 2)
        self.assertIsNotNone(info.battery)
        self.assertIsNotNone(info.mains)
        self.assertIsNone(info.usb)
        assert info.battery is not None and info.mains is not None
        self.assertEqual(info.mains.type, "Mains")
        self.assertIs(info.mains.online, False)
        self.assertEqual(info.battery.name, "BAT1")
        self.assertEqual(info.battery_percent, 80.0)
        self.assertEqual(info.status, "Discharging")
        self.assertFalse(info.ac_online)
        self.assertFalse(info.is_charging)
        self.assertTrue(info.is_discharging)
        self.assertFalse(info.pd)
        self.assertEqual(info.adapter, "")

        # power_now=0 → считаем по напряжению и току: 7.6 В × 1 А = 7.6 Вт.
        self.assertAlmostEqual(info.battery.voltage_v or 0.0, 7.6)
        self.assertAlmostEqual(info.battery.current_a or 0.0, 1.0)
        self.assertAlmostEqual(info.charge_power_w or 0.0, 7.6)
        # До пустого: 30.4 Вт·ч / 7.6 Вт = 4 ч = 240 мин.
        self.assertAlmostEqual(info.time_to_empty_min or 0.0, 240.0)
        self.assertIsNone(info.time_to_full_min)

    def test_parse_charging_pd(self) -> None:
        info = pi.parse_power_info_output(POWER_CHARGING_PD)
        self.assertIsNotNone(info.usb)
        self.assertIsNotNone(info.battery)
        self.assertIsNone(info.mains)
        assert info.usb is not None and info.battery is not None
        self.assertEqual(info.usb.usb_type, "USB_PD")
        self.assertTrue(info.usb.online)
        self.assertTrue(info.ac_online)
        self.assertTrue(info.pd)
        self.assertEqual(info.adapter, "USB_PD")
        self.assertTrue(info.is_charging)
        self.assertFalse(info.is_discharging)
        self.assertAlmostEqual(info.charge_power_w or 0.0, 12.6)
        # До полного: (40 - 20) Вт·ч / 12.6 Вт × 60 = 95.238 мин.
        self.assertAlmostEqual(info.time_to_full_min or 0.0, (20.0 / 12.6) * 60.0, places=4)
        self.assertIsNone(info.time_to_empty_min)
        self.assertEqual(info.battery.energy_now_wh, 20.0)
        self.assertEqual(info.battery.energy_full_wh, 40.0)

    def test_power_fallback_current_times_voltage(self) -> None:
        text = "\n".join([
            "@@PSU@@BAT1",
            "type=Battery",
            "status=Charging",
            "capacity=10",
            "voltage_now=8000000",
            "current_now=1000000",
            "power_now=0",
            "energy_now=4000000",
            "energy_full=40000000",
            "@@PSU@@AC",
            "type=Mains",
            "online=1",
        ])
        info = pi.parse_power_info_output(text)
        self.assertTrue(info.ac_online)
        self.assertEqual(info.adapter, "AC")
        self.assertFalse(info.pd)
        self.assertAlmostEqual(info.charge_power_w or 0.0, 8.0)
        # 36 Вт·ч / 8 Вт = 4.5 ч = 270 мин.
        self.assertAlmostEqual(info.time_to_full_min or 0.0, 270.0)

    def test_full_capacity_from_energy_and_edge_cases(self) -> None:
        text = "\n".join([
            "@@PSU@@BAT0",
            "type=Battery",
            "status=Full",
            "voltage_now=8400000",
            "current_now=0",
            "power_now=0",
            "energy_now=15000000",
            "energy_full=60000000",
            "usb_type=Unknown",
        ])
        info = pi.parse_power_info_output(text)
        assert info.battery is not None
        self.assertAlmostEqual(info.battery.capacity or 0.0, 25.0)
        # usb_type=Unknown игнорируется, online нет, но status=Full → питание от сети.
        self.assertEqual(info.battery.usb_type, "")
        self.assertEqual(info.adapter, "AC")
        self.assertFalse(info.pd)
        self.assertEqual(info.time_to_full_min, 0.0)
        self.assertTrue(info.ac_online)

        # Некорректные значения не ломают парсер.
        broken = "\n".join([
            "@@PSU@@BAT1",
            "type=Battery",
            "status=Unknown",
            "capacity=abc",
            "voltage_now=",
            "current_now=oops",
            "online=maybe",
            "garbage line without equals",
        ])
        parsed = pi.parse_power_info_output(broken)
        assert parsed.battery is not None
        self.assertIsNone(parsed.battery.capacity)
        self.assertIsNone(parsed.battery.voltage_now)
        self.assertIsNone(parsed.battery.current_now)
        self.assertIsNone(parsed.battery.online)
        self.assertIsNone(parsed.charge_power_w)
        self.assertIsNone(parsed.time_to_full_min)
        self.assertIsNone(parsed.time_to_empty_min)

        empty = pi.parse_power_info_output("")
        self.assertEqual(empty.supplies, [])
        self.assertFalse(empty.has_battery)
        self.assertIsNone(empty.battery_percent)
        self.assertEqual(empty.status, "")
        self.assertIsNone(empty.charge_power_w)
        self.assertEqual(empty.adapter, "")
        self.assertFalse(empty.ac_online)

        # CRLF и «online=yes».
        crlf = POWER_CHARGING_PD.replace("\n", "\r\n").replace("online=1", "online=yes")
        crlf_info = pi.parse_power_info_output(crlf)
        self.assertTrue(crlf_info.usb is not None and crlf_info.usb.online)

    def test_power_w_property_priority(self) -> None:
        supply = pi.PowerSupply(
            name="BAT1",
            type="Battery",
            voltage_now=7_600_000,
            current_now=-2_000_000,
            power_now=0,
        )
        self.assertAlmostEqual(supply.power_w or 0.0, 15.2)
        supply.power_now = 10_000_000
        self.assertAlmostEqual(supply.power_w or 0.0, 10.0)
        supply.power_now = None
        supply.current_now = None
        self.assertIsNone(supply.power_w)

    def test_fetch_power_info_remote(self) -> None:
        ssh = RecordingSSH([CommandResult("", POWER_DISCHARGING, "", 0)])
        info = pi.fetch_power_info(ssh)
        self.assertEqual(len(ssh.calls), 1)
        self.assertIn(pi.POWER_SUPPLY_DIR, ssh.calls[0])
        self.assertEqual(ssh.commands[0][1], 10.0)
        self.assertAlmostEqual(info.charge_power_w or 0.0, 7.6)

        failing = RecordingSSH([CommandResult("", "", "sh: permission denied", 126)])
        with self.assertRaises(DeckSSHError) as ctx:
            pi.fetch_power_info(failing)
        self.assertIn("питании", str(ctx.exception))
        self.assertIn("sh: permission denied", str(ctx.exception))

        # Ненулевой код, но данные в stdout — парсим без исключения.
        partial = RecordingSSH([CommandResult("", POWER_DISCHARGING, "warning", 1)])
        self.assertAlmostEqual(pi.fetch_power_info(partial).charge_power_w or 0.0, 7.6)

        with self.assertRaises(DeckSSHError):
            pi.fetch_power_info(RecordingSSH([DeckSSHError("обрыв")]))

    def test_format_duration_minutes(self) -> None:
        self.assertEqual(pi.format_duration_minutes(None), "—")
        self.assertEqual(pi.format_duration_minutes(0), "0 мин")
        self.assertEqual(pi.format_duration_minutes(45), "45 мин")
        self.assertEqual(pi.format_duration_minutes(60), "1 ч 00 мин")
        self.assertEqual(pi.format_duration_minutes(75), "1 ч 15 мин")
        self.assertEqual(pi.format_duration_minutes(125.4), "2 ч 05 мин")
        self.assertEqual(pi.format_duration_minutes(-5), "—")
        self.assertEqual(pi.format_duration_minutes(float("nan")), "—")
        self.assertEqual(pi.format_duration_minutes("bad"), "—")  # type: ignore[arg-type]


if __name__ == "__main__":
    unittest.main()
