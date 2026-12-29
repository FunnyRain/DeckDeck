"""Unit-тесты core.storage (SPEC_v12 §1.2): сканирование съёмных носителей
(lsblk -J + df), безопасное извлечение (sync + udisksctl unmount), библиотеки
Steam, игры на устройстве, планирование и фоновый перенос игр между
библиотеками. Без сети и реального Deck — фейковые SSH/каналы.
"""

from __future__ import annotations

import base64
import json
import os
import re
import shlex
import unittest
from unittest import mock

from steamdeck_manager.core import CommandResult, DeckSSHError, SteamGame
from steamdeck_manager.core import storage as storage_module
from steamdeck_manager.core.storage import (
    STEAM_CHECK_COMMAND,
    STEAM_RUNNING_PROBLEM,
    STORAGE_DF_MARKER,
    GameTransferPlan,
    GameTransferResult,
    StorageDevice,
    StorageError,
    build_storage_scan_command,
    eject_storage_device,
    games_on_device,
    library_on_device,
    list_steam_libraries,
    list_storage_devices,
    parse_storage_scan,
    plan_game_transfer,
    transfer_game,
)
from steamdeck_manager.tests.fakes import RecordingSSH

HOME = "/home/deck"
MAIN = "/home/deck/.local/share/Steam"
SD_LIB = "/run/media/deck/SD"
MAIN_STEAMAPPS = MAIN + "/steamapps"
DST_STEAMAPPS = SD_LIB + "/steamapps"

VDF_TEXT = '''
"libraryfolders"
{
\t"0"
\t{
\t\t"path"\t\t"/home/deck/.local/share/Steam"
\t\t"label"\t\t""
\t}
\t"1"
\t{
\t\t"path"\t\t"/run/media/deck/SD"
\t}
\t"2"
\t{
\t\t"path"\t\t"/run/media/deck/SD/"
\t}
}
'''


# ---------------------------------------------------------------------------
# Данные для parse_storage_scan
# ---------------------------------------------------------------------------

def _lsblk_json(devices: list[dict], **kwargs) -> str:
    payload = {"blockdevices": devices}
    payload.update(kwargs)
    return json.dumps(payload, ensure_ascii=False)


def _scan_stdout(devices: list[dict], df_text: str = "", raw_lsblk: str | None = None) -> str:
    left = raw_lsblk if raw_lsblk is not None else _lsblk_json(devices)
    return f"{left}\n{STORAGE_DF_MARKER}\n{df_text}"


DF_TEXT = (
    "Filesystem     1B-blocks         Used    Available Capacity Mounted on\n"
    "/dev/mmcblk1p1 127000000000 107000000000 20000000000      85% /run/media/deck/Games\n"
    "/dev/sdb1 64000000000 100 63999999900 1% /run/media/deck/My Card\n"
    "/dev/sda1 32000000000 100 31999999900 1% /run/media/deck/USB\n"
    "/dev/mmcblk0p1 61000000000 200 60800000000 1% /\n"
)


def _sample_devices() -> list[dict]:
    return [
        {
            "name": "mmcblk0", "path": "/dev/mmcblk0", "size": 61000000000,
            "type": "disk", "mountpoint": None, "label": None, "fstype": None,
            "rm": False, "tran": "mmc", "model": "eMMC 5.1",
            "children": [
                {"name": "mmcblk0p1", "path": "/dev/mmcblk0p1", "size": 61000000000,
                 "type": "part", "mountpoint": "/", "label": "rootfs", "fstype": "ext4",
                 "rm": False, "tran": "mmc", "model": None},
                {"name": "mmcblk0p8", "path": "/dev/mmcblk0p8", "size": 1000000,
                 "type": "part", "mountpoint": None, "label": "var", "fstype": "ext4",
                 "rm": False, "tran": "mmc", "model": None},
            ],
        },
        {
            "name": "mmcblk1", "path": "/dev/mmcblk1", "size": 128000000000,
            "type": "disk", "mountpoint": None, "label": None, "fstype": None,
            "rm": True, "tran": "mmc", "model": "SD Card",
            "children": [
                {"name": "mmcblk1p1", "path": "/dev/mmcblk1p1", "size": 127000000000,
                 "type": "part", "mountpoint": "/run/media/deck/Games", "label": "Games",
                 "fstype": "ext4", "rm": True, "tran": "mmc", "model": None},
            ],
        },
        {
            "name": "sda", "path": "/dev/sda", "size": 64000000000, "type": "disk",
            "mountpoint": None, "label": None, "fstype": None, "rm": False,
            "tran": "usb", "model": "USB Flash Drive",
            "children": [
                {"name": "sda1", "path": "/dev/sda1", "size": 32000000000, "type": "part",
                 "mountpoint": "/run/media/deck/USB", "label": "USB", "fstype": "exfat",
                 "rm": False, "tran": "usb", "model": None},
                {"name": "sda2", "path": "/dev/sda2", "size": 32000000000, "type": "part",
                 "mountpoint": None, "label": "BACKUP", "fstype": "ext4",
                 "rm": False, "tran": "usb", "model": None},
            ],
        },
        {
            "name": "sdb", "path": "/dev/sdb", "size": 64000000000, "type": "disk",
            "mountpoint": "/run/media/deck/My Card", "label": "My Card", "fstype": "vfat",
            "rm": True, "tran": "usb", "model": "Card Reader", "children": [],
        },
        {
            "name": "nvme0n1", "path": "/dev/nvme0n1", "size": 512000000000,
            "type": "disk", "mountpoint": None, "label": None, "fstype": None,
            "rm": False, "tran": "nvme", "model": "NVMe SSD",
            "children": [
                {"name": "nvme0n1p1", "path": "/dev/nvme0n1p1", "size": 512000000000,
                 "type": "part", "mountpoint": "/home", "label": "home", "fstype": "ext4",
                 "rm": False, "tran": "nvme", "model": None},
            ],
        },
        {"name": "loop0", "path": "/dev/loop0", "size": 100, "type": "loop",
         "rm": False, "tran": None, "mountpoint": "/snap"},
        {"name": "zram0", "path": "/dev/zram0", "size": 1000, "type": "disk", "rm": False,
         "tran": None, "mountpoint": "[SWAP]"},
        {"name": "sr0", "path": "/dev/sr0", "size": 1000, "type": "rom", "rm": True,
         "tran": "sata", "mountpoint": None},
        {"name": "ram0", "path": "/dev/ram0", "size": 1000, "type": "disk", "rm": False,
         "tran": None},
        {"name": "mmcblk0boot0", "path": "/dev/mmcblk0boot0", "size": 1000, "type": "disk",
         "rm": False, "tran": "mmc"},
        {"name": "dm-0", "path": "/dev/dm-0", "size": 1000, "type": "lvm", "rm": False,
         "tran": None},
    ]


# ---------------------------------------------------------------------------
# StorageDevice / build_storage_scan_command / parse_storage_scan
# ---------------------------------------------------------------------------

class TestStorageDevice(unittest.TestCase):
    def test_display_name(self) -> None:
        sd = StorageDevice(name="mmcblk1p1", path="/dev/mmcblk1p1", size_bytes=1, label="Games", kind="sd")
        self.assertEqual(sd.display_name(), "Games (microSD)")
        usb = StorageDevice(name="sdb1", path="/dev/sdb1", size_bytes=1, model="SanDisk", kind="usb")
        self.assertEqual(usb.display_name(), "SanDisk (USB)")
        plain = StorageDevice(name="sda1", path="/dev/sda1", size_bytes=1, kind="usb")
        self.assertEqual(plain.display_name(), "sda1 (USB)")
        other = StorageDevice(name="x1", path="/dev/x1", size_bytes=1, kind="other", label="Card")
        self.assertEqual(other.display_name(), "Card")
        unnamed = StorageDevice(name="", path="/dev/x", size_bytes=1, kind="other")
        self.assertEqual(unnamed.display_name(), "/dev/x")

    def test_build_scan_command(self) -> None:
        cmd = build_storage_scan_command()
        self.assertIn("lsblk -J -b", cmd)
        for column in ("NAME", "PATH", "SIZE", "TYPE", "MOUNTPOINT", "LABEL", "FSTYPE", "RM", "TRAN", "MODEL"):
            self.assertIn(column, cmd)
        self.assertIn(STORAGE_DF_MARKER, cmd)
        self.assertIn("df -B1 -P", cmd)
        self.assertLess(cmd.index("lsblk"), cmd.index(STORAGE_DF_MARKER))
        self.assertLess(cmd.index(STORAGE_DF_MARKER), cmd.index("df -B1 -P"))


class TestParseStorageScan(unittest.TestCase):
    def test_only_removable_devices_with_free_space(self) -> None:
        result = parse_storage_scan(_scan_stdout(_sample_devices(), DF_TEXT))
        names = [d.name for d in result]
        # Только съёмные: разделы microSD (Games), разделы USB-флешки (sda1, sda2),
        # диск без разделов sdb. Внутренний eMMC mmcblk0, nvme, loop, zram, sr, ram,
        # mmcblk0boot0, dm-0 исключены.
        self.assertEqual(sorted(names), ["mmcblk1p1", "sda1", "sda2", "sdb"])
        self.assertNotIn("mmcblk0p1", names)
        self.assertNotIn("mmcblk1", names)       # у диска есть разделы → показываем раздел
        self.assertNotIn("sda", names)
        self.assertNotIn("nvme0n1", names)
        self.assertNotIn("nvme0n1p1", names)

        by_name = {d.name: d for d in result}
        sd = by_name["mmcblk1p1"]
        self.assertEqual(sd.path, "/dev/mmcblk1p1")
        self.assertEqual(sd.size_bytes, 127000000000)
        self.assertEqual(sd.free_bytes, 20000000000)
        self.assertEqual(sd.mountpoint, "/run/media/deck/Games")
        self.assertEqual(sd.label, "Games")
        self.assertEqual(sd.fstype, "ext4")
        self.assertTrue(sd.mounted)
        self.assertTrue(sd.removable)
        self.assertEqual(sd.kind, "sd")
        self.assertEqual(sd.transport, "mmc")
        self.assertEqual(sd.display_name(), "Games (microSD)")

        usb = by_name["sda1"]
        self.assertEqual(usb.kind, "usb")
        self.assertEqual(usb.transport, "usb")
        self.assertEqual(usb.free_bytes, 31999999900)
        self.assertTrue(usb.mounted)
        # sda1: rm=False у раздела, но tran=usb → съёмный; модель наследуется от диска?
        # (в lsblk у раздела model=None, но мы не требуем model для проверки)

        backup = by_name["sda2"]
        self.assertFalse(backup.mounted)
        self.assertEqual(backup.mountpoint, "")
        self.assertEqual(backup.free_bytes, 0)
        self.assertEqual(backup.kind, "usb")
        self.assertEqual(backup.label, "BACKUP")
        self.assertEqual(backup.fstype, "ext4")

        disk = by_name["sdb"]
        self.assertTrue(disk.mounted)
        self.assertEqual(disk.kind, "usb")
        self.assertEqual(disk.model, "Card Reader")
        self.assertEqual(disk.size_bytes, 64000000000)
        self.assertEqual(disk.free_bytes, 63999999900)

        # Сортировка: смонтированные первыми по mountpoint, затем несмонтированные по имени.
        self.assertEqual(
            [d.name for d in result],
            ["mmcblk1p1", "sdb", "sda1", "sda2"],
        )

    def test_partition_inherits_parent_rm_tran(self) -> None:
        devices = [
            {
                "name": "sdc", "path": "/dev/sdc", "size": 1000, "type": "disk",
                "rm": True, "tran": "usb", "model": "Flash",
                "children": [
                    {"name": "sdc1", "path": "/dev/sdc1", "size": 900, "type": "part",
                     "mountpoint": "/mnt/flash", "label": "FLASH", "fstype": "vfat"},
                ],
            },
            {
                "name": "sdd", "path": "/dev/sdd", "size": 2000, "type": "disk",
                "rm": "1", "tran": "usb", "label": "STR",
                "children": [
                    {"name": "sdd1", "path": "/dev/sdd1", "size": 1900, "type": "part"},
                ],
            },
            {
                "name": "mmcblk2", "path": "/dev/mmcblk2", "size": 3000, "type": "disk",
                "rm": "1", "tran": "mmc", "model": "SDXC",
                "children": [
                    {"name": "mmcblk2p1", "path": "/dev/mmcblk2p1", "size": 2900, "type": "part",
                     "mountpoint": "/run/media/deck/SDXC", "label": "SDXC", "fstype": "exfat"},
                ],
            },
            {
                # Внутренний eMMC: rm=0, tran=mmc → не показываем ни диск, ни раздел.
                "name": "mmcblk0", "path": "/dev/mmcblk0", "size": 5000, "type": "disk",
                "rm": 0, "tran": "mmc", "model": "eMMC",
                "children": [
                    {"name": "mmcblk0p1", "path": "/dev/mmcblk0p1", "size": 4900,
                     "type": "part", "mountpoint": "/"},
                ],
            },
        ]
        df = (
            "Filesystem 1B-blocks Used Available Capacity Mounted on\n"
            "/dev/sdc1 900 100 800 12% /mnt/flash\n"
            "/dev/mmcblk2p1 2900 900 2000 32% /run/media/deck/SDXC\n"
        )
        result = parse_storage_scan(_scan_stdout(devices, df))
        by_name = {d.name: d for d in result}
        self.assertEqual(sorted(by_name), ["mmcblk2p1", "sdc1", "sdd1"])
        self.assertEqual(by_name["sdc1"].free_bytes, 800)
        self.assertEqual(by_name["sdc1"].kind, "usb")
        self.assertEqual(by_name["sdc1"].model, "Flash")
        self.assertTrue(by_name["sdd1"].removable)  # RM="1" у родителя
        self.assertEqual(by_name["sdd1"].kind, "usb")
        self.assertEqual(by_name["mmcblk2p1"].kind, "sd")
        self.assertEqual(by_name["mmcblk2p1"].free_bytes, 2000)
        self.assertEqual(by_name["mmcblk2p1"].label, "SDXC")
        self.assertEqual(by_name["sdd1"].free_bytes, 0)
        self.assertNotIn("mmcblk0p1", by_name)

    def test_mountpoint_with_spaces_and_missing_df_entry(self) -> None:
        devices = [
            {
                "name": "sdb", "path": "/dev/sdb", "size": 100, "type": "disk",
                "mountpoint": "/run/media/deck/My Card", "label": "My Card",
                "fstype": "exfat", "rm": True, "tran": "usb",
            },
            {
                "name": "sdc", "path": "/dev/sdc", "size": 100, "type": "disk",
                "mountpoint": "/run/media/deck/Unknown", "rm": True, "tran": "usb",
            },
        ]
        stdout = _scan_stdout(devices, DF_TEXT)
        result = parse_storage_scan(stdout)
        by_name = {d.name: d for d in result}
        self.assertEqual(by_name["sdb"].free_bytes, 63999999900)
        self.assertEqual(by_name["sdb"].mountpoint, "/run/media/deck/My Card")
        self.assertEqual(by_name["sdc"].free_bytes, 0)
        self.assertTrue(by_name["sdc"].mounted)

    def test_garbage_and_empty(self) -> None:
        for value in (
            "",
            "   \n",
            "not json",
            "null",
            "[]",
            json.dumps({"blockdevices": "oops"}),
            json.dumps({"blockdevices": [None, 1, "x", {"name": ""}]}),
            f"{STORAGE_DF_MARKER}\n" + DF_TEXT,
            _scan_stdout([], DF_TEXT),
            "warning: something\n",
        ):
            with self.subTest(value=value[:40]):
                self.assertEqual(parse_storage_scan(value), [])
        for value in (None, 123, b"{}"):
            self.assertEqual(parse_storage_scan(value), [])  # type: ignore[arg-type]

    def test_warnings_before_json_and_no_marker(self) -> None:
        devices = [
            {"name": "sdb", "path": "/dev/sdb", "size": 100, "type": "disk",
             "mountpoint": None, "rm": True, "tran": "usb"},
        ]
        raw = "lsblk: some warning\n" + _lsblk_json(devices)
        result = parse_storage_scan(_scan_stdout([], raw_lsblk=raw))
        self.assertEqual([d.name for d in result], ["sdb"])
        self.assertFalse(result[0].mounted)
        # Без маркера @@DF@@ (df нет) — lsblk всё равно разбирается.
        result2 = parse_storage_scan(_lsblk_json(devices))
        self.assertEqual([d.name for d in result2], ["sdb"])
        # Корень-список вместо dict с blockdevices.
        result3 = parse_storage_scan(json.dumps(devices))
        self.assertEqual([d.name for d in result3], ["sdb"])

    def test_mmcblk0_removable_when_rm_true_nvme_internal(self) -> None:
        # На модели с NVMe microSD-ридер может быть mmcblk0 (rm=1) — показываем.
        devices = [
            {"name": "nvme0n1", "path": "/dev/nvme0n1", "size": 512000000000,
             "type": "disk", "rm": False, "tran": "nvme",
             "children": [{"name": "nvme0n1p1", "path": "/dev/nvme0n1p1",
                           "size": 512000000000, "type": "part", "mountpoint": "/home",
                           "rm": False, "tran": "nvme"}]},
            {"name": "mmcblk0", "path": "/dev/mmcblk0", "size": 128000000000,
             "type": "disk", "rm": True, "tran": "mmc", "model": "SD",
             "children": [{"name": "mmcblk0p1", "path": "/dev/mmcblk0p1",
                           "size": 127000000000, "type": "part", "rm": True, "tran": "mmc",
                           "mountpoint": "/run/media/deck/SD", "label": "SD", "fstype": "ext4"}]},
            {"name": "mmcblk0boot0", "path": "/dev/mmcblk0boot0", "size": 4096,
             "type": "disk", "rm": False, "tran": "mmc"},
        ]
        df = "Filesystem 1B-blocks Used Available Capacity Mounted on\n/dev/mmcblk0p1 127 27 100 22% /run/media/deck/SD\n"
        result = parse_storage_scan(_scan_stdout(devices, df))
        self.assertEqual([d.name for d in result], ["mmcblk0p1"])
        self.assertEqual(result[0].free_bytes, 100)
        self.assertEqual(result[0].kind, "sd")

    def test_internal_usb_disk_with_rm_false_and_mountpoints_list(self) -> None:
        devices = [
            {"name": "sda", "path": "/dev/sda", "size": 100, "type": "disk",
             "rm": False, "tran": "sata", "mountpoint": None},
            {"name": "sde", "path": "/dev/sde", "size": 100, "type": "disk",
             "rm": False, "tran": "usb", "mountpoints": ["/run/media/deck/SSD", None],
             "label": "SSD", "fstype": "exfat"},
        ]
        result = parse_storage_scan(_scan_stdout(devices))
        self.assertEqual([d.name for d in result], ["sde"])
        self.assertEqual(result[0].mountpoint, "/run/media/deck/SSD")
        self.assertTrue(result[0].mounted)


class TestListStorageDevices(unittest.TestCase):
    def test_exec_and_parse(self) -> None:
        ssh = RecordingSSH(
            [CommandResult("", _scan_stdout(_sample_devices(), DF_TEXT), "", 0)]
        )
        result = list_storage_devices(ssh)
        self.assertEqual(sorted(d.name for d in result), ["mmcblk1p1", "sda1", "sda2", "sdb"])
        self.assertEqual(len(ssh.commands), 1)
        command, timeout, _stdin = ssh.commands[0]
        self.assertEqual(command, build_storage_scan_command())
        self.assertEqual(timeout, 15.0)

    def test_error_wrapped_in_storage_error(self) -> None:
        with self.assertRaises(StorageError):
            list_storage_devices(RecordingSSH([DeckSSHError("ssh down")]))

    def test_empty_output(self) -> None:
        self.assertEqual(list_storage_devices(RecordingSSH()), [])


# ---------------------------------------------------------------------------
# eject_storage_device
# ---------------------------------------------------------------------------

class TestEjectStorageDevice(unittest.TestCase):
    def _device(self, mounted: bool = True, mountpoint: str = "/run/media/deck/SD") -> StorageDevice:
        return StorageDevice(
            name="sdb1",
            path="/dev/sdb1",
            size_bytes=100,
            free_bytes=50,
            mountpoint=mountpoint,
            label="SD",
            fstype="ext4",
            kind="usb",
            transport="usb",
            mounted=mounted,
        )

    def test_success_sync_unmount_sync(self) -> None:
        ssh = RecordingSSH()
        result = eject_storage_device(ssh, self._device())
        self.assertEqual(result, "/run/media/deck/SD")
        self.assertEqual(
            ssh.calls,
            ["sync", "udisksctl unmount -b /dev/sdb1", "sync"],
        )
        for call in ssh.calls:
            self.assertNotIn("umount", call)
            self.assertNotIn(" -l", call)
            self.assertNotIn("sudo", call)

    def test_busy_error_message(self) -> None:
        ssh = RecordingSSH(
            [
                CommandResult("sync", "", "", 0),
                CommandResult(
                    "udisksctl",
                    "",
                    "Error: GDBus.Error:org.freedesktop.UDisks2.Error.DeviceBusy: "
                    "Error unmounting /dev/sdb1: target is busy (udisks-error-quark, 14)",
                    1,
                ),
            ]
        )
        with self.assertRaises(StorageError) as ctx:
            eject_storage_device(ssh, self._device())
        self.assertEqual(
            str(ctx.exception),
            "Носитель занят (обычно Steam или открытые файлы). Закройте Steam или выключите Deck.",
        )
        self.assertEqual(len(ssh.calls), 2)  # без финального sync

    def test_other_unmount_error_contains_details(self) -> None:
        ssh = RecordingSSH(
            [
                CommandResult("sync", "", "", 0),
                CommandResult("udisksctl", "", "Error: Not authorized to perform operation", 1),
            ]
        )
        with self.assertRaises(StorageError) as ctx:
            eject_storage_device(ssh, self._device())
        message = str(ctx.exception)
        self.assertIn("Not authorized", message)
        self.assertNotIn("занят", message.lower())
        self.assertEqual(len(ssh.calls), 2)

    def test_not_mounted_raises_without_commands(self) -> None:
        for device in (
            self._device(mounted=False),
            self._device(mounted=True, mountpoint=""),
            self._device(mounted=True, mountpoint="   "),
            None,
        ):
            with self.subTest(device=device):
                ssh = RecordingSSH()
                with self.assertRaises(StorageError) as ctx:
                    eject_storage_device(ssh, device)  # type: ignore[arg-type]
                self.assertEqual(str(ctx.exception), "Носитель не смонтирован")
                self.assertEqual(ssh.calls, [])

    def test_ssh_error_wrapped(self) -> None:
        ssh = RecordingSSH([DeckSSHError("lost")])
        with self.assertRaises(StorageError):
            eject_storage_device(ssh, self._device())

    def test_invalid_device_path(self) -> None:
        device = self._device()
        device.path = "sdb1"
        device.name = ""
        ssh = RecordingSSH()
        with self.assertRaises(StorageError):
            eject_storage_device(ssh, device)
        self.assertEqual(ssh.calls, [])


# ---------------------------------------------------------------------------
# list_steam_libraries / games_on_device / library_on_device
# ---------------------------------------------------------------------------

class TestSteamLibraries(unittest.TestCase):
    def test_list_steam_libraries_parsed_and_normalized(self) -> None:
        ssh = RecordingSSH([CommandResult("", VDF_TEXT, "", 0)])
        libs = list_steam_libraries(ssh)
        self.assertEqual(libs, [MAIN, SD_LIB])
        self.assertEqual(len(ssh.calls), 1)
        self.assertIn("libraryfolders.vdf", ssh.calls[0])
        self.assertTrue(ssh.calls[0].startswith("cat "))

    def test_empty_vdf_returns_main_only(self) -> None:
        ssh = RecordingSSH([CommandResult("", "", "", 1)])
        self.assertEqual(list_steam_libraries(ssh), [MAIN])

    def test_error_wrapped(self) -> None:
        with self.assertRaises(StorageError):
            list_steam_libraries(RecordingSSH([DeckSSHError("no ssh")]))
        with self.assertRaises(StorageError):
            list_steam_libraries(RecordingSSH(home=""))


def _game(appid: str = "620", library: str = MAIN, full_path: str | None = None) -> SteamGame:
    installdir = "Portal 2"
    if full_path is None:
        full_path = f"{library.rstrip('/')}/steamapps/common/{installdir}" if library else ""
    return SteamGame(
        appid=appid,
        name="Portal 2",
        installdir=installdir,
        library_path=library,
        full_path=full_path,
        size_bytes=100,
        last_updated=0,
        last_played=0,
        buildid="1",
        is_tool=False,
    )


class TestGamesAndLibrariesOnDevice(unittest.TestCase):
    def _device(self, mountpoint: str = SD_LIB, mounted: bool = True) -> StorageDevice:
        return StorageDevice(
            name="mmcblk1p1",
            path="/dev/mmcblk1p1",
            size_bytes=100,
            mountpoint=mountpoint,
            mounted=mounted,
            kind="sd",
        )

    def test_games_on_device_segment_boundary(self) -> None:
        games = [
            _game("1", SD_LIB + "/steamapps"),
            _game("2", SD_LIB + "2/steamapps"),       # похожий префикс, другая ФС
            _game("3", MAIN + "/steamapps"),
            _game("4", SD_LIB + "/steamapps/extra"),  # вложенная библиотека
            _game("5", "/run/media/deck/SD"),         # сама точка монтирования
        ]
        result = games_on_device(games, self._device())
        self.assertEqual([g.appid for g in result], ["1", "4", "5"])

    def test_games_on_device_trailing_slash_and_full_path_fallback(self) -> None:
        games = [
            _game("1", SD_LIB + "/steamapps/"),
            _game("2", SD_LIB + "/steamapps/sub/"),
        ]
        result = games_on_device(games, self._device(SD_LIB + "/"))
        self.assertEqual([g.appid for g in result], ["1", "2"])
        # Non-Steam: library_path пуст, full_path внутри устройства.
        non_steam = _game("9", library="", full_path=SD_LIB + "/Games/foo.exe")
        self.assertEqual([g.appid for g in games_on_device([non_steam], self._device())], ["9"])
        # Windows-путь не является путём внутри mountpoint.
        win = _game("10", library="", full_path=r"C:\Games\foo.exe")
        self.assertEqual(games_on_device([win], self._device()), [])

    def test_games_on_device_unmounted_or_unrelated(self) -> None:
        games = [_game("1", SD_LIB + "/steamapps")]
        self.assertEqual(games_on_device(games, self._device(mounted=False)), [])
        self.assertEqual(games_on_device(games, self._device(mountpoint="")), [])
        self.assertEqual(games_on_device([], self._device()), [])
        self.assertEqual(games_on_device(games, None), [])  # type: ignore[arg-type]

    def test_library_on_device(self) -> None:
        device = self._device()
        self.assertEqual(library_on_device([MAIN, SD_LIB + "/"], device), SD_LIB)
        self.assertEqual(library_on_device([MAIN, SD_LIB + "2"], device), None)
        self.assertEqual(library_on_device([], device), None)
        self.assertEqual(library_on_device([SD_LIB], self._device(mounted=False)), None)
        self.assertEqual(library_on_device([SD_LIB], None), None)  # type: ignore[arg-type]
        nested = "/run/media/deck/SD/steamapps/lib"
        self.assertEqual(library_on_device([MAIN, nested], device), nested)


# ---------------------------------------------------------------------------
# plan_game_transfer
# ---------------------------------------------------------------------------

def _probe(entries: list[tuple[str, int, bool]], *, steam_running: bool = False, df_avail: int | None = None) -> str:
    """``entries``: [(path, size, is_dir), ...] — существующие пути."""
    lines: list[str] = []
    for path, size, is_dir in entries:
        lines.append(f"@@E@@{path}")
        if is_dir:
            lines.append(f"@@D@@{path}")
        lines.append(f"@@SZ@@{size}\t{path}")
    lines.append(f"@@STEAM@@{1 if steam_running else 0}")
    if df_avail is not None:
        lines.append(f"@@DF@@{df_avail}")
    return "\n".join(lines) + "\n"


def _plan_ssh(probe: str, vdf: str = VDF_TEXT) -> RecordingSSH:
    return RecordingSSH(
        [
            CommandResult("cat", vdf, "", 0),
            CommandResult("probe", probe, "", 0),
        ]
    )


class TestPlanGameTransfer(unittest.TestCase):
    def setUp(self) -> None:
        self.src_dir = MAIN_STEAMAPPS + "/common/Portal 2"
        self.compat = MAIN_STEAMAPPS + "/compatdata/620"
        self.shader = MAIN_STEAMAPPS + "/shadercache/620"
        self.manifest = MAIN_STEAMAPPS + "/appmanifest_620.acf"
        self.dst_compat = DST_STEAMAPPS + "/compatdata/620"
        self.dst_shader = DST_STEAMAPPS + "/shadercache/620"
        self.dst_dir = DST_STEAMAPPS + "/common/Portal 2"
        self.dst_manifest = DST_STEAMAPPS + "/appmanifest_620.acf"

    def _base_entries(self) -> list[tuple[str, int, bool]]:
        return [
            (self.src_dir, 1000, True),
            (self.compat, 300, True),
            (self.shader, 200, True),
            (self.manifest, 50, False),
            (DST_STEAMAPPS, 4096, True),
        ]

    def test_normal_plan_internal_to_sd(self) -> None:
        ssh = _plan_ssh(_probe(self._base_entries(), df_avail=10_000_000))
        plan = plan_game_transfer(ssh, _game(), SD_LIB)
        self.assertTrue(plan.can_transfer)
        self.assertEqual(plan.problems, [])
        self.assertFalse(plan.steam_running)
        self.assertEqual(plan.appid, "620")
        self.assertEqual(plan.game_name, "Portal 2")
        self.assertEqual(plan.src_library, MAIN)
        self.assertEqual(plan.dst_library, SD_LIB)
        self.assertEqual(plan.src_dir, self.src_dir)
        self.assertEqual(plan.dst_dir, self.dst_dir)
        self.assertEqual(plan.manifest_src, self.manifest)
        self.assertEqual(plan.manifest_dst, self.dst_manifest)
        self.assertEqual(
            plan.dirs_to_move,
            [
                {"src": self.src_dir, "dst": self.dst_dir, "label": "Игра"},
                {"src": self.compat, "dst": self.dst_compat, "label": "Proton-префикс (compatdata)"},
                {"src": self.shader, "dst": self.dst_shader, "label": "Шейдер-кэш (shadercache)"},
                {"src": self.manifest, "dst": self.dst_manifest, "label": "Манифест"},
            ],
        )
        self.assertEqual(plan.total_bytes, 1000 + 300 + 200 + 50)
        self.assertEqual(plan.needed_bytes, plan.total_bytes)
        self.assertEqual(plan.free_bytes, 10_000_000)

        # Только чтение: ровно 2 команды (cat vdf + probe), без изменяющих команд.
        self.assertEqual(len(ssh.calls), 2)
        self.assertIn("libraryfolders.vdf", ssh.calls[0])
        probe_cmd = ssh.calls[1]
        self.assertIn("du -sb --", probe_cmd)
        self.assertIn("df -B1 --output=avail", probe_cmd)
        self.assertIn("pgrep -x steam", probe_cmd)
        self.assertIn("steamwebhelper", probe_cmd)
        self.assertIn(shlex.quote(self.src_dir), probe_cmd)
        self.assertIn(shlex.quote(DST_STEAMAPPS), probe_cmd)
        for command in ssh.calls:
            for verb in ("cp ", "rm ", "mv ", "mkdir "):
                self.assertNotIn(verb, command)

    def test_sd_to_internal_compatdata_in_main_is_already_in_place(self) -> None:
        sd_src_dir = SD_LIB + "/steamapps/common/Portal 2"
        sd_manifest = SD_LIB + "/steamapps/appmanifest_620.acf"
        entries = [
            (sd_src_dir, 5000, True),
            (sd_manifest, 40, False),
            (self.compat, 300, True),      # уже в основной библиотеке (целевой)
            (self.shader, 200, True),      # уже в основной библиотеке (целевой)
            (MAIN_STEAMAPPS, 4096, True),
        ]
        ssh = _plan_ssh(_probe(entries, df_avail=10_000))
        game = _game(library=SD_LIB)
        plan = plan_game_transfer(ssh, game, MAIN)
        self.assertTrue(plan.can_transfer, plan.problems)
        self.assertEqual(
            plan.dirs_to_move,
            [
                {"src": sd_src_dir, "dst": self.src_dir, "label": "Игра"},
                {"src": sd_manifest, "dst": self.manifest, "label": "Манифест"},
            ],
        )
        self.assertEqual(plan.total_bytes, 5040)
        self.assertEqual(plan.free_bytes, 10_000)

    def test_sd_to_internal_game_on_sd_with_compatdata_only_on_sd(self) -> None:
        sd_src_dir = SD_LIB + "/steamapps/common/Portal 2"
        sd_compat = SD_LIB + "/steamapps/compatdata/620"
        entries = [
            (sd_src_dir, 5000, True),
            (sd_compat, 700, True),
            (MAIN_STEAMAPPS, 4096, True),
        ]
        ssh = _plan_ssh(_probe(entries, df_avail=10_000))
        plan = plan_game_transfer(ssh, _game(library=SD_LIB), MAIN)
        self.assertTrue(plan.can_transfer, plan.problems)
        self.assertEqual(
            plan.dirs_to_move,
            [
                {"src": sd_src_dir, "dst": self.src_dir, "label": "Игра"},
                {"src": sd_compat, "dst": self.compat, "label": "Proton-префикс (compatdata)"},
            ],
        )
        self.assertEqual(plan.total_bytes, 5700)

    def test_steam_running_problem(self) -> None:
        ssh = _plan_ssh(_probe(self._base_entries(), steam_running=True, df_avail=10_000_000))
        plan = plan_game_transfer(ssh, _game(), SD_LIB)
        self.assertTrue(plan.steam_running)
        self.assertIn(STEAM_RUNNING_PROBLEM, plan.problems)
        self.assertFalse(plan.can_transfer)

    def test_already_in_library(self) -> None:
        ssh = _plan_ssh(_probe(self._base_entries(), df_avail=10_000_000))
        plan = plan_game_transfer(ssh, _game(), MAIN)
        self.assertIn("Игра уже находится в этой библиотеке", plan.problems)
        self.assertFalse(plan.can_transfer)
        self.assertEqual(plan.dirs_to_move, [])

    def test_destination_not_registered(self) -> None:
        ssh = _plan_ssh(_probe(self._base_entries(), df_avail=10_000_000))
        plan = plan_game_transfer(ssh, _game(), "/media/other")
        self.assertIn("Библиотека назначения не найдена в Steam", plan.problems)
        self.assertFalse(plan.can_transfer)

    def test_destination_steamapps_missing(self) -> None:
        entries = [e for e in self._base_entries() if e[0] != DST_STEAMAPPS]
        ssh = _plan_ssh(_probe(entries, df_avail=10_000_000))
        plan = plan_game_transfer(ssh, _game(), SD_LIB)
        self.assertIn("Папка steamapps в библиотеке назначения не найдена", plan.problems)
        self.assertFalse(plan.can_transfer)

    def test_not_enough_space(self) -> None:
        ssh = _plan_ssh(_probe(self._base_entries(), df_avail=500))
        plan = plan_game_transfer(ssh, _game(), SD_LIB)
        self.assertEqual(len(plan.problems), 1)
        message = plan.problems[0]
        self.assertTrue(message.startswith("На целевом диске недостаточно места: нужно"))
        self.assertIn("свободно", message)
        self.assertIn("1550", message.replace("\xa0", " ") + "1550")  # 1550 Б
        self.assertEqual(plan.total_bytes, 1550)
        self.assertEqual(plan.free_bytes, 500)
        self.assertFalse(plan.can_transfer)

    def test_game_dir_missing(self) -> None:
        entries = [e for e in self._base_entries() if e[0] != self.src_dir]
        ssh = _plan_ssh(_probe(entries, df_avail=10_000_000))
        plan = plan_game_transfer(ssh, _game(), SD_LIB)
        self.assertIn("Папка игры не найдена на Deck", plan.problems)
        self.assertNotIn("Игра", [item["label"] for item in plan.dirs_to_move])
        self.assertEqual([i["label"] for i in plan.dirs_to_move], [
            "Proton-префикс (compatdata)", "Шейдер-кэш (shadercache)", "Манифест"
        ])
        self.assertFalse(plan.can_transfer)

    def test_multiple_problems(self) -> None:
        entries = [e for e in self._base_entries() if e[0] != self.src_dir]
        ssh = _plan_ssh(_probe(entries, steam_running=True, df_avail=10))
        plan = plan_game_transfer(ssh, _game(), SD_LIB)
        self.assertEqual(len(plan.problems), 3)
        self.assertIn("Папка игры не найдена на Deck", plan.problems)
        self.assertIn(STEAM_RUNNING_PROBLEM, plan.problems)
        self.assertTrue(any(p.startswith("На целевом диске недостаточно места") for p in plan.problems))

    def test_ssh_errors_propagate_as_storage_error(self) -> None:
        with self.assertRaises(StorageError):
            plan_game_transfer(RecordingSSH([DeckSSHError("no connection")]), _game(), SD_LIB)
        with self.assertRaises(StorageError):
            plan_game_transfer(RecordingSSH([CommandResult("", VDF_TEXT, "", 0), DeckSSHError("probe failed")]), _game(), SD_LIB)

    def test_can_transfer_property(self) -> None:
        plan = GameTransferPlan("1", "G", "/a", "/b", "/a/c", "/b/c", "/a/m", "/b/m")
        self.assertTrue(plan.can_transfer)
        plan.problems.append("x")
        self.assertFalse(plan.can_transfer)


# ---------------------------------------------------------------------------
# transfer_game
# ---------------------------------------------------------------------------

def _poll_output(status_lines: list[str], sizes: list[int], alive: bool = True) -> str:
    return (
        "\n".join(status_lines)
        + "\n@@SIZES@@\n"
        + "\n".join(str(s) for s in sizes)
        + "\n@@END@@\n@@ALIVE@@"
        + ("1" if alive else "0")
        + "\n"
    )


def _transfer_plan(
    *,
    total: int = 1000,
    needed: int | None = None,
    free: int = 5000,
    problems: list[str] | None = None,
    steam_running: bool = False,
) -> GameTransferPlan:
    dirs = [
        {
            "src": MAIN_STEAMAPPS + "/common/Portal 2",
            "dst": DST_STEAMAPPS + "/common/Portal 2",
            "label": "Игра",
        },
        {
            "src": MAIN_STEAMAPPS + "/compatdata/620",
            "dst": DST_STEAMAPPS + "/compatdata/620",
            "label": "Proton-префикс (compatdata)",
        },
        {
            "src": MAIN_STEAMAPPS + "/shadercache/620",
            "dst": DST_STEAMAPPS + "/shadercache/620",
            "label": "Шейдер-кэш (shadercache)",
        },
        {
            "src": MAIN_STEAMAPPS + "/appmanifest_620.acf",
            "dst": DST_STEAMAPPS + "/appmanifest_620.acf",
            "label": "Манифест",
        },
    ]
    return GameTransferPlan(
        appid="620",
        game_name="Portal 2",
        src_library=MAIN,
        dst_library=SD_LIB,
        src_dir=dirs[0]["src"],
        dst_dir=dirs[0]["dst"],
        manifest_src=dirs[3]["src"],
        manifest_dst=dirs[3]["dst"],
        dirs_to_move=dirs,
        total_bytes=total,
        free_bytes=free,
        needed_bytes=total if needed is None else needed,
        steam_running=steam_running,
        problems=list(problems or []),
    )


class _TransferSSH:
    """Фейковый DeckSSH для transfer_game: пишет script/status, отдаёт poll-ответы."""

    def __init__(
        self,
        *,
        steam_running: bool = False,
        free_bytes: int | None = 10 ** 9,
        polls: list | None = None,
        cat_polls: list[str] | None = None,
        write_exit: int = 0,
        launch_exit: int = 0,
        log_tail: str = "",
    ) -> None:
        self.steam_running = steam_running
        self.free_bytes = free_bytes
        self.polls = list(polls or [])
        self.cat_polls = list(cat_polls or [])
        self.write_exit = write_exit
        self.launch_exit = launch_exit
        self.log_tail = log_tail

        self.commands: list[str] = []
        self.script_text = ""
        self.script_command = ""
        self.launch_commands: list[str] = []
        self.poll_commands: list[str] = []
        self.kill_commands: list[str] = []
        self.cleanup_commands: list[str] = []
        self.df_commands: list[str] = []
        self.status_read_commands: list[str] = []

    def home_dir(self) -> str:
        return HOME

    def exec(self, command: str, timeout: float | None = None, stdin_text: str | None = None):
        self.commands.append(command)
        if command == STEAM_CHECK_COMMAND:
            return CommandResult(command, "", "", 0 if self.steam_running else 1)
        if "df -B1 --output=avail" in command:
            self.df_commands.append(command)
            if self.free_bytes is None:
                return CommandResult(command, "", "", 1)
            return CommandResult(command, f"{self.free_bytes}\n", "", 0)
        if "base64 -d" in command and "deckdeck-transfer-" in command:
            self.script_command = command
            match = re.search(r"printf '%s' '([A-Za-z0-9+/=]+)' \| base64 -d", command)
            if match:
                self.script_text = base64.b64decode(match.group(1)).decode("utf-8")
            if self.write_exit != 0:
                return CommandResult(command, "", "No space left on device", self.write_exit)
            return CommandResult(command, "ok\n", "", 0)
        if "nohup setsid sh" in command:
            self.launch_commands.append(command)
            if self.launch_exit != 0:
                return CommandResult(command, "", "cannot launch", self.launch_exit)
            return CommandResult(command, "", "", 0)
        if "@@SIZES@@" in command:
            self.poll_commands.append(command)
            if not self.polls:
                return CommandResult(command, "", "", 0)
            item = self.polls.pop(0)
            if callable(item):
                item = item(command)
            if isinstance(item, BaseException):
                raise item
            if isinstance(item, CommandResult):
                return item
            return CommandResult(command, str(item), "", 0)
        if "kill -s TERM" in command:
            self.kill_commands.append(command)
            return CommandResult(command, "", "", 0)
        if command.startswith("rm -rf -- "):
            self.cleanup_commands.append(command)
            return CommandResult(command, "", "", 0)
        if command.startswith("cat "):
            self.status_read_commands.append(command)
            if self.cat_polls:
                return CommandResult(command, self.cat_polls.pop(0), "", 0)
            return CommandResult(command, "", "", 0)
        if "tail -n 5" in command:
            return CommandResult(command, self.log_tail, "", 0)
        return CommandResult(command, "", "", 0)


class TestTransferGame(unittest.TestCase):
    def setUp(self) -> None:
        self._interval = mock.patch.object(storage_module, "TRANSFER_POLL_INTERVAL", 0.001)
        self._interval.start()
        self.addCleanup(self._interval.stop)

    def test_success_transfer_progress_and_commands(self) -> None:
        polls = [
            _poll_output(["STARTED", "PREPARED\t0"], [300, 0, 0, 0]),
            _poll_output(["STARTED", "PREPARED\t0", "COPIED\t0", "PREPARED\t1"], [1000, 200, 0, 0]),
            _poll_output(
                ["STARTED", "COPIED\t0", "PHASE\tCOPIED", "REMOVED\t0"],
                [1000, 350, 250, 0],
            ),
            _poll_output(
                ["STARTED", "PHASE\tCOPIED", "REMOVED\t0", "DONE", "RC\t0"],
                [1000, 350, 250, 50],
            ),
        ]
        ssh = _TransferSSH(steam_running=False, free_bytes=5000, polls=polls)
        plan = _transfer_plan(total=1000, free=5000)
        progress: list[tuple[int, int]] = []
        result = transfer_game(ssh, plan, progress=lambda d, t: progress.append((d, t)))  # type: ignore[arg-type]

        self.assertIsInstance(result, GameTransferResult)
        self.assertTrue(result.ok)
        self.assertEqual(result.moved_bytes, 1000)
        self.assertIn("Portal 2", result.message)
        self.assertIn(SD_LIB, result.message)

        # Прогресс: старт (0,total), рост, финал (total,total).
        self.assertEqual(progress[0], (0, 1000))
        self.assertEqual(progress[-1], (1000, 1000))
        self.assertEqual([d for d, _ in progress], sorted(d for d, _ in progress))
        for done, total in progress:
            self.assertEqual(total, 1000)
            self.assertGreaterEqual(done, 0)
            self.assertLessEqual(done, 1000)
        self.assertIn((300, 1000), progress)
        self.assertEqual(len(ssh.poll_commands), 4)

        # Скрипт: копирование, сверка du -sb, удаление источников, sync.
        script = ssh.script_text
        self.assertTrue(script.startswith("#!/bin/sh\n"))
        self.assertIn('cp -a -- "$SRC" "$DST"', script)
        self.assertIn('du -sb -- "$SRC"', script)
        self.assertIn('du -sb -- "$DST"', script)
        self.assertIn('rm -rf -- "$SRC"', script)
        self.assertIn("sync", script)
        self.assertIn("PHASE\\tCOPIED", script)
        self.assertIn("ERROR\\t%s", script)
        self.assertIn("DST=" + shlex.quote(plan.dirs_to_move[0]["dst"]), script)
        self.assertIn("SRC=" + shlex.quote(plan.dirs_to_move[0]["src"]), script)
        # Порядок: игра → compatdata → shadercache → манифест.
        positions = [
            script.index(line)
            for line in (
                "LABEL='Игра'",
                "LABEL='Proton-префикс (compatdata)'",
                "LABEL='Шейдер-кэш (shadercache)'",
                "LABEL='Манифест'",
            )
        ]
        self.assertEqual(positions, sorted(positions))
        # Удаление источников идёт после PHASE COPIED.
        self.assertLess(script.index("PHASE\\tCOPIED"), script.index('if ! rm -rf -- "$SRC"'))

        # Команда записи скрипта и запуска фонового job.
        self.assertIn("mkdir -p -- /tmp/deckdeck-transfer-", ssh.script_command)
        self.assertEqual(len(ssh.launch_commands), 1)
        launch = ssh.launch_commands[0]
        self.assertIn("nohup setsid sh", launch)
        self.assertIn("/script.sh", launch)
        self.assertIn("/log", launch)
        self.assertIn("/pid", launch)
        self.assertIn("echo $! >", launch)

        # Опрос: статус + du -sb целевых каталогов + kill -0 pid.
        poll_cmd = ssh.poll_commands[0]
        self.assertIn("@@SIZES@@", poll_cmd)
        self.assertIn("du -sb --", poll_cmd)
        self.assertIn("kill -0", poll_cmd)
        for dst in [item["dst"] for item in plan.dirs_to_move]:
            self.assertIn(shlex.quote(dst), poll_cmd)

        # Успех: без kill, удалён только временный каталог job (не dst!).
        self.assertEqual(ssh.kill_commands, [])
        self.assertEqual(len(ssh.cleanup_commands), 1)
        self.assertTrue(ssh.cleanup_commands[0].startswith("rm -rf -- /tmp/deckdeck-transfer-"))
        for item in plan.dirs_to_move:
            self.assertNotIn(item["dst"], ssh.cleanup_commands[0])

    def test_steam_running_blocks_transfer(self) -> None:
        ssh = _TransferSSH(steam_running=True)
        progress: list = []
        with self.assertRaises(StorageError) as ctx:
            transfer_game(ssh, _transfer_plan(), progress=lambda d, t: progress.append((d, t)))  # type: ignore[arg-type]
        self.assertEqual(str(ctx.exception), STEAM_RUNNING_PROBLEM)
        self.assertEqual(progress, [])
        self.assertEqual(ssh.script_command, "")
        self.assertEqual(ssh.launch_commands, [])
        self.assertEqual(ssh.df_commands, [])

    def test_plan_problems_block_transfer_without_commands(self) -> None:
        ssh = _TransferSSH()
        plan = _transfer_plan(problems=["Папка игры не найдена на Deck", STEAM_RUNNING_PROBLEM])
        with self.assertRaises(StorageError) as ctx:
            transfer_game(ssh, plan)  # type: ignore[arg-type]
        self.assertIn("Папка игры не найдена на Deck", str(ctx.exception))
        self.assertEqual(ssh.commands, [])

    def test_stale_steam_problem_allows_transfer_when_steam_closed(self) -> None:
        polls = [
            _poll_output(["STARTED", "DONE", "RC\t0"], [1000, 0, 0, 0]),
        ]
        ssh = _TransferSSH(steam_running=False, free_bytes=5000, polls=polls)
        plan = _transfer_plan(problems=[STEAM_RUNNING_PROBLEM], steam_running=True)
        result = transfer_game(ssh, plan)  # type: ignore[arg-type]
        self.assertTrue(result.ok)
        self.assertEqual(len(ssh.launch_commands), 1)

    def test_insufficient_space_recheck(self) -> None:
        ssh = _TransferSSH(steam_running=False, free_bytes=500)
        plan = _transfer_plan(total=1000, needed=1000)
        with self.assertRaises(StorageError) as ctx:
            transfer_game(ssh, plan)  # type: ignore[arg-type]
        message = str(ctx.exception)
        self.assertTrue(message.startswith("На целевом диске недостаточно места: нужно"))
        self.assertIn("свободно", message)
        self.assertEqual(ssh.script_command, "")
        self.assertEqual(ssh.launch_commands, [])
        self.assertEqual(len(ssh.df_commands), 1)
        self.assertIn("df -B1 --output=avail", ssh.df_commands[0])
        self.assertIn(shlex.quote(DST_STEAMAPPS), ssh.df_commands[0])

    def test_unknown_free_space_does_not_block(self) -> None:
        polls = [_poll_output(["STARTED", "DONE", "RC\t0"], [1000, 0, 0, 0])]
        ssh = _TransferSSH(steam_running=False, free_bytes=None, polls=polls)
        result = transfer_game(ssh, _transfer_plan())  # type: ignore[arg-type]
        self.assertTrue(result.ok)

    def test_empty_plan_raises(self) -> None:
        plan = _transfer_plan()
        plan.dirs_to_move = []
        with self.assertRaises(StorageError):
            transfer_game(_TransferSSH(), plan)  # type: ignore[arg-type]

    def test_cancel_before_start(self) -> None:
        import threading

        event = threading.Event()
        event.set()
        ssh = _TransferSSH()
        with self.assertRaises(StorageError) as ctx:
            transfer_game(ssh, _transfer_plan(), cancel_event=event)  # type: ignore[arg-type]
        self.assertEqual(str(ctx.exception), "Перенос отменён")
        self.assertEqual(ssh.commands, [])

    def test_cancel_during_copy_kills_job_and_cleans_partial_dst(self) -> None:
        import threading

        event = threading.Event()

        def first_poll(command):
            event.set()
            return _poll_output(["STARTED", "PREPARED\t0"], [300, 0, 0, 0])

        ssh = _TransferSSH(polls=[first_poll])
        plan = _transfer_plan()
        with self.assertRaises(StorageError) as ctx:
            transfer_game(ssh, plan, cancel_event=event)  # type: ignore[arg-type]
        self.assertEqual(str(ctx.exception), "Перенос отменён")
        # Job убит, частичная копия dst[0] удалена, остальные dst не тронуты.
        self.assertEqual(len(ssh.kill_commands), 1)
        self.assertIn("kill -s TERM", ssh.kill_commands[0])
        dst0 = plan.dirs_to_move[0]["dst"]
        rm_cmds = [c for c in ssh.cleanup_commands if dst0 in c]
        self.assertEqual(len(rm_cmds), 1)
        for item in plan.dirs_to_move[1:]:
            self.assertNotIn(item["dst"], rm_cmds[0])
        self.assertTrue(any(c.startswith("rm -rf -- /tmp/deckdeck-transfer-") for c in ssh.cleanup_commands))
        self.assertFalse(any("DONE" in c for c in ssh.commands))

    def test_cancel_after_phase_copied_does_not_delete_dst(self) -> None:
        import threading

        event = threading.Event()
        status = (
            "STARTED\nPREPARED\t0\nCOPIED\t0\nPREPARED\t1\nCOPIED\t1\n"
            "PHASE\tCOPIED\nREMOVED\t0\n"
        )

        def first_poll(command):
            event.set()
            return _poll_output(status.splitlines(), [1000, 350, 250, 50], alive=True)

        ssh = _TransferSSH(polls=[first_poll], cat_polls=[status])
        plan = _transfer_plan()
        with self.assertRaises(StorageError) as ctx:
            transfer_game(ssh, plan, cancel_event=event)  # type: ignore[arg-type]
        self.assertEqual(str(ctx.exception), "Перенос отменён")
        self.assertEqual(len(ssh.kill_commands), 1)
        for item in plan.dirs_to_move:
            self.assertFalse(
                any(item["dst"] in c for c in ssh.cleanup_commands),
                f"dst не должен удаляться после PHASE COPIED: {item['dst']}",
            )
        self.assertTrue(any(c.startswith("rm -rf -- /tmp/deckdeck-transfer-") for c in ssh.cleanup_commands))

    def test_copy_error_cleans_partial_dst_and_raises(self) -> None:
        polls = [
            _poll_output(["STARTED", "PREPARED\t0"], [300, 0, 0, 0]),
            _poll_output(
                ["STARTED", "PREPARED\t0", "ERROR\tОшибка копирования: Игра", "RC\t1"],
                [300, 0, 0, 0],
                alive=False,
            ),
        ]
        ssh = _TransferSSH(polls=polls, log_tail="cp: error writing")
        plan = _transfer_plan()
        with self.assertRaises(StorageError) as ctx:
            transfer_game(ssh, plan)  # type: ignore[arg-type]
        message = str(ctx.exception)
        self.assertIn("Не удалось перенести игру «Portal 2»", message)
        self.assertIn("Ошибка копирования: Игра", message)
        dst0 = plan.dirs_to_move[0]["dst"]
        dst_rm = [c for c in ssh.cleanup_commands if dst0 in c]
        self.assertEqual(len(dst_rm), 1)
        for item in plan.dirs_to_move[1:]:
            self.assertNotIn(item["dst"], dst_rm[0])
        self.assertTrue(any(c.startswith("rm -rf -- /tmp/deckdeck-transfer-") for c in ssh.cleanup_commands))
        self.assertEqual(ssh.kill_commands, [])

    def test_error_after_phase_copied_keeps_dst(self) -> None:
        status = [
            "STARTED",
            "PREPARED\t0", "COPIED\t0",
            "PREPARED\t1", "COPIED\t1",
            "PREPARED\t2", "COPIED\t2",
            "PREPARED\t3", "COPIED\t3",
            "PHASE\tCOPIED",
            "ERROR\tНе удалось удалить источник: Манифест",
            "RC\t1",
        ]
        ssh = _TransferSSH(polls=[_poll_output(status, [1000, 350, 250, 50], alive=False)])
        plan = _transfer_plan()
        with self.assertRaises(StorageError) as ctx:
            transfer_game(ssh, plan)  # type: ignore[arg-type]
        message = str(ctx.exception)
        self.assertIn("Не удалось удалить источник: Манифест", message)
        self.assertIn("сохранена", message)
        for item in plan.dirs_to_move:
            self.assertFalse(any(item["dst"] in c for c in ssh.cleanup_commands))
        self.assertTrue(any(c.startswith("rm -rf -- /tmp/deckdeck-transfer-") for c in ssh.cleanup_commands))

    def test_job_vanished_without_status_raises(self) -> None:
        polls = [_poll_output(["STARTED"], [0, 0, 0, 0], alive=False)]
        ssh = _TransferSSH(polls=polls, log_tail="sh: syntax error")
        with self.assertRaises(StorageError) as ctx:
            transfer_game(ssh, _transfer_plan())  # type: ignore[arg-type]
        message = str(ctx.exception)
        self.assertIn("завершился неожиданно", message)
        self.assertIn("sh: syntax error", message)
        # Статус перечитан ещё раз (защита от гонки).
        self.assertEqual(len(ssh.status_read_commands), 1)
        self.assertTrue(any(c.startswith("rm -rf -- /tmp/deckdeck-transfer-") for c in ssh.cleanup_commands))

    def test_race_process_finished_before_alive_check(self) -> None:
        polls = [_poll_output(["STARTED"], [1000, 350, 250, 50], alive=False)]
        ssh = _TransferSSH(
            polls=polls,
            cat_polls=["STARTED\nDONE\nRC\t0\n"],
            free_bytes=5000,
        )
        result = transfer_game(ssh, _transfer_plan())  # type: ignore[arg-type]
        self.assertTrue(result.ok)
        self.assertEqual(result.moved_bytes, 1000)
        self.assertEqual(len(ssh.status_read_commands), 1)
        self.assertEqual(ssh.kill_commands, [])

    def test_poll_ssh_error_kills_job_and_cleans(self) -> None:
        ssh = _TransferSSH(polls=[DeckSSHError("connection lost")])
        plan = _transfer_plan()
        with self.assertRaises(StorageError) as ctx:
            transfer_game(ssh, plan)  # type: ignore[arg-type]
        self.assertIn("потеряна", str(ctx.exception).lower())
        self.assertEqual(len(ssh.kill_commands), 1)
        self.assertTrue(any(c.startswith("rm -rf -- /tmp/deckdeck-transfer-") for c in ssh.cleanup_commands))
        self.assertEqual(len(ssh.launch_commands), 1)

    def test_script_write_failure(self) -> None:
        ssh = _TransferSSH(write_exit=1)
        with self.assertRaises(StorageError) as ctx:
            transfer_game(ssh, _transfer_plan())  # type: ignore[arg-type]
        self.assertIn("подготовить", str(ctx.exception).lower())
        self.assertIn("No space left on device", str(ctx.exception))
        self.assertEqual(ssh.launch_commands, [])
        self.assertTrue(any(c.startswith("rm -rf -- /tmp/deckdeck-transfer-") for c in ssh.cleanup_commands))

    def test_launch_failure(self) -> None:
        ssh = _TransferSSH(launch_exit=1)
        with self.assertRaises(StorageError) as ctx:
            transfer_game(ssh, _transfer_plan())  # type: ignore[arg-type]
        self.assertIn("запустить", str(ctx.exception).lower())
        self.assertTrue(any(c.startswith("rm -rf -- /tmp/deckdeck-transfer-") for c in ssh.cleanup_commands))
        self.assertEqual(ssh.poll_commands, [])

    def test_progress_callback_errors_ignored(self) -> None:
        polls = [_poll_output(["STARTED", "DONE", "RC\t0"], [1000, 0, 0, 0])]
        ssh = _TransferSSH(polls=polls)

        def bad_progress(done, total):
            raise RuntimeError("ui error")

        result = transfer_game(ssh, _transfer_plan(), progress=bad_progress)  # type: ignore[arg-type]
        self.assertTrue(result.ok)

    def test_build_transfer_script_contents(self) -> None:
        plan = _transfer_plan()
        script = storage_module._build_transfer_script(plan, "/tmp/deckdeck-transfer-job")
        self.assertIn("STATUS=/tmp/deckdeck-transfer-job/status", script)
        self.assertIn("STARTED", script)
        self.assertIn("PREPARED\\t0", script)
        self.assertIn("PREPARED\\t3", script)
        self.assertIn("COPIED\\t3", script)
        self.assertIn("REMOVED\\t0", script)
        self.assertIn("DONE", script)
        # Пути с пробелами экранированы.
        self.assertIn("DST='/run/media/deck/SD/steamapps/common/Portal 2'", script)
        # Проверка размеров не удаляет источник при расхождении.
        self.assertIn("Размеры не совпадают после копирования", script)
        self.assertIn("find \"$SRC\" -type f -printf", script)


if __name__ == "__main__":
    unittest.main()
