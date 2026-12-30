"""Unit-тесты ядра Steam Deck Manager (без сети и реального Steam Deck).

Проверяются:
* импорт и публичный API пакета ``steamdeck_manager.core``;
* модели данных (CommandResult, RemoteEntry) и иерархия исключений;
* Profile / ProfileStore: сериализация, атомарное сохранение, устойчивость
  к битому JSON, upsert/delete, DPAPI-шифрование пароля;
* DeckSSH: логика листинга/создания каталогов/удаления/переименования,
  потоковая загрузка и скачивание с докачкой, прогрессом и отменой
  (через лёгкий эмулятор SFTP, без реальных соединений);
* DeckOps: парсинг статуса, быстрые пути, скриншоты, режим «не засыпать»
  (через поддельный SSH-объект) и форматирование.
"""

from __future__ import annotations

import base64
import dataclasses
import datetime
import errno
import json
import os
import posixpath
import shlex
import socket
import stat
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

import paramiko

from steamdeck_manager import core
from steamdeck_manager.core import (
    CommandResult,
    DeckConnectionError,
    DeckOps,
    DeckSSHError,
    DeckSSH,
    Profile,
    ProfileStore,
    ProgressCallback,
    RemoteEntry,
    TransferCancelled,
)
from steamdeck_manager.core import deck_ops as deck_ops_module
from steamdeck_manager.core import mods as mods_module
from steamdeck_manager.core import profiles as profiles_module
from steamdeck_manager.core import settings as settings_module
from steamdeck_manager.core import ssh_client as ssh_client_module
from steamdeck_manager.core import steamgriddb as steamgriddb_module
from steamdeck_manager.core.deck_ops import (
    AWAKE_SERVICE,
    DESKTOP_PROCESS_PREFIXES,
    GAMING_PROCESS_PREFIXES,
    REMOTE_ENV_PREFIX,
    Uptime,
    build_check_dirs_command,
    build_find_screenshots_command,
    build_is_awake_command,
    build_screenshot_command,
    build_set_awake_command,
    build_status_command,
    build_stop_awake_command,
    compose_quick_paths,
    default_screenshot_path,
    detect_session_mode,
    empty_status,
    format_uptime,
    parse_screenshot_find_output,
    parse_status_output,
    pick_ipv4,
)
from steamdeck_manager.core.ssh_client import _ProgressTracker

HAS_DPAPI = profiles_module._crypt32 is not None


# ===========================================================================
# Вспомогательные тестовые объекты (без сети)
# ===========================================================================

def _connected_patch():
    """Патч свойства ``DeckSSH.connected`` -> True (для проверки логики без сети)."""
    return mock.patch.object(
        DeckSSH, "connected", new_callable=mock.PropertyMock, return_value=True
    )


def _make_data(size: int) -> bytes:
    """Детерминированные «случайные» данные заданного размера."""
    pattern = bytes(range(256))
    return (pattern * (size // len(pattern) + 1))[:size]


class _FakeAttr:
    """Аналог paramiko.SFTPAttributes."""

    def __init__(
        self,
        filename: str = "",
        st_mode: int = 0,
        st_size: int = 0,
        st_mtime: float = 0.0,
        st_atime: float = 0.0,
    ) -> None:
        self.filename = filename
        self.st_mode = st_mode
        self.st_size = st_size
        self.st_mtime = st_mtime
        self.st_atime = st_atime


class _FakeRemoteFile:
    """Файловый объект в памяти, имитирующий paramiko.SFTPFile."""

    def __init__(self, sftp: "FakeSFTP", path: str, mode: str, initial: bytes = b"") -> None:
        self.sftp = sftp
        self.path = path
        self.mode = mode
        self.closed = False
        self._data = bytearray(initial)
        self._pos = 0
        self.write_calls = 0
        self.read_calls = 0
        if "w" in mode:
            self._data = bytearray()
            sftp.files_data[path] = b""
            sftp._register_file(path, 0)
        if "a" in mode:
            self._pos = len(self._data)

    def seek(self, offset: int, whence: int = 0) -> int:
        if whence == 0:
            self._pos = offset
        elif whence == 1:
            self._pos += offset
        else:
            self._pos = len(self._data) + offset
        return self._pos

    def read(self, size: int = -1) -> bytes:
        if self.closed:
            raise ValueError("read from closed file")
        self.read_calls += 1
        if size is None or size < 0:
            size = max(len(self._data) - self._pos, 0)
        chunk = bytes(self._data[self._pos : self._pos + size])
        self._pos += len(chunk)
        return chunk

    def write(self, data: bytes) -> int:
        if self.closed:
            raise ValueError("write to closed file")
        if isinstance(data, str):
            data = data.encode("utf-8")
        end = self._pos + len(data)
        if end > len(self._data):
            self._data.extend(b"\x00" * (end - len(self._data)))
        self._data[self._pos : end] = data
        self._pos = end
        self.write_calls += 1
        return len(data)

    def flush(self) -> None:
        return None

    def close(self) -> None:
        if not self.closed:
            self.closed = True
            self.sftp.files_data[self.path] = bytes(self._data)
            self.sftp._register_file(self.path, len(self._data))


class FakeSFTP:
    """Мини-эмулятор SFTP-клиента Paramiko для проверки DeckSSH без сети."""

    def __init__(self) -> None:
        self.entries: dict[str, _FakeAttr] = {}
        self.children: dict[str, list[_FakeAttr]] = {}
        self.stat_targets: dict[str, _FakeAttr] = {}
        self.files_data: dict[str, bytes] = {}
        self.normalize_result = "/home/deck"
        self.normalize_error = False
        self.normalize_calls = 0
        self.open_handles: list[_FakeRemoteFile] = []
        self.utime_calls: list[tuple[str, tuple[float, float]]] = []
        self.chmod_calls: list[tuple[str, int]] = []
        self.removed: list[str] = []
        self.rmdir_calls: list[str] = []
        self.rename_calls: list[tuple[str, str]] = []
        for directory in (
            "/",
            "/home",
            "/home/deck",
            "/home/deck/Documents",
            "/home/deck/.config",
            "/home/deck/Pictures",
        ):
            self.add_dir(directory)

    # -- наполнение --------------------------------------------------------

    def add_dir(self, path: str, mtime: float = 100.0) -> None:
        attr = _FakeAttr(posixpath.basename(path), stat.S_IFDIR | 0o755, 4096, mtime)
        self.entries[path] = attr
        self.children[path] = []
        parent = posixpath.dirname(path)
        if parent and parent != path:
            self._add_child(parent, attr)

    def add_file(self, path: str, data: bytes = b"", mtime: float = 100.0) -> None:
        attr = _FakeAttr(posixpath.basename(path), stat.S_IFREG | 0o644, len(data), mtime)
        self.entries[path] = attr
        self.files_data[path] = bytes(data)
        self._add_child(posixpath.dirname(path), attr)

    def add_link(self, path: str, target: _FakeAttr | None, mtime: float = 100.0) -> None:
        attr = _FakeAttr(posixpath.basename(path), stat.S_IFLNK | 0o777, 12, mtime)
        self.entries[path] = attr
        if target is not None:
            self.stat_targets[path] = target
        self._add_child(posixpath.dirname(path), attr)

    def _add_child(self, parent: str, attr: _FakeAttr) -> None:
        lst = self.children.setdefault(parent, [])
        lst[:] = [c for c in lst if c.filename != attr.filename]
        lst.append(
            _FakeAttr(attr.filename, attr.st_mode, attr.st_size, attr.st_mtime, attr.st_atime)
        )

    def _register_file(self, path: str, size: int) -> None:
        existing = self.entries.get(path)
        if existing is not None and not stat.S_ISDIR(existing.st_mode):
            existing.st_size = size
            parent = posixpath.dirname(path)
            if parent in self.children:
                self._add_child(parent, existing)
            return
        attr = _FakeAttr(posixpath.basename(path), stat.S_IFREG | 0o644, size, 300.0)
        self.entries[path] = attr
        parent = posixpath.dirname(path)
        if parent:
            self._add_child(parent, attr)

    # -- API SFTPClient ----------------------------------------------------

    def get_channel(self):
        return mock.Mock(closed=False)

    def normalize(self, path: str = ".") -> str:
        self.normalize_calls += 1
        if self.normalize_error:
            raise IOError("normalize failed")
        return self.normalize_result

    def listdir_attr(self, path: str) -> list[_FakeAttr]:
        path = posixpath.normpath(path)
        if path not in self.children:
            raise FileNotFoundError(errno.ENOENT, "No such file", path)
        return list(self.children[path])

    def stat(self, path: str) -> _FakeAttr:
        path = posixpath.normpath(path)
        if path in self.stat_targets:
            return self.stat_targets[path]
        if path in self.entries:
            return self.entries[path]
        raise FileNotFoundError(errno.ENOENT, "No such file", path)

    def lstat(self, path: str) -> _FakeAttr:
        path = posixpath.normpath(path)
        if path in self.entries:
            return self.entries[path]
        raise FileNotFoundError(errno.ENOENT, "No such file", path)

    def mkdir(self, path: str) -> None:
        path = posixpath.normpath(path)
        if path in self.entries:
            raise OSError(errno.EEXIST, "File exists", path)
        parent = posixpath.dirname(path)
        if parent and parent not in self.children:
            raise FileNotFoundError(errno.ENOENT, "No such file or directory", path)
        attr = _FakeAttr(posixpath.basename(path), stat.S_IFDIR | 0o755, 4096, 200.0)
        self.entries[path] = attr
        self.children[path] = []
        if parent:
            self._add_child(parent, attr)

    def rmdir(self, path: str) -> None:
        path = posixpath.normpath(path)
        self.rmdir_calls.append(path)
        if path not in self.children:
            raise FileNotFoundError(errno.ENOENT, "No such file", path)
        if self.children[path]:
            raise OSError(errno.ENOTEMPTY, "Directory not empty", path)
        del self.entries[path]
        parent = posixpath.dirname(path)
        if parent in self.children:
            self.children[parent] = [
                c for c in self.children[parent] if c.filename != posixpath.basename(path)
            ]
        del self.children[path]

    def remove(self, path: str) -> None:
        path = posixpath.normpath(path)
        attr = self.entries.get(path)
        if attr is None:
            raise FileNotFoundError(errno.ENOENT, "No such file", path)
        if stat.S_ISDIR(attr.st_mode):
            raise OSError(errno.EISDIR, "Is a directory", path)
        del self.entries[path]
        self.files_data.pop(path, None)
        self.stat_targets.pop(path, None)
        self.removed.append(path)
        parent = posixpath.dirname(path)
        if parent in self.children:
            self.children[parent] = [
                c for c in self.children[parent] if c.filename != posixpath.basename(path)
            ]

    def rename(self, old: str, new: str) -> None:
        old = posixpath.normpath(old)
        new = posixpath.normpath(new)
        self.rename_calls.append((old, new))
        if old not in self.entries:
            raise FileNotFoundError(errno.ENOENT, "No such file", old)
        attr = self.entries.pop(old)
        data = self.files_data.pop(old, None)
        attr.filename = posixpath.basename(new)
        self.entries[new] = attr
        if data is not None:
            self.files_data[new] = data
        old_parent = posixpath.dirname(old)
        if old_parent in self.children:
            self.children[old_parent] = [
                c for c in self.children[old_parent] if c.filename != posixpath.basename(old)
            ]
        self._add_child(posixpath.dirname(new), attr)

    def open(self, path: str, mode: str = "r", bufsize: int = -1) -> _FakeRemoteFile:
        path = posixpath.normpath(path)
        if "r+" in mode:
            if path not in self.entries:
                raise FileNotFoundError(errno.ENOENT, "No such file", path)
            handle = _FakeRemoteFile(self, path, mode, self.files_data.get(path, b""))
        elif "w" in mode:
            parent = posixpath.dirname(path)
            if parent and parent not in self.children:
                raise FileNotFoundError(errno.ENOENT, "No such file or directory", path)
            if path in self.entries and stat.S_ISDIR(self.entries[path].st_mode):
                raise OSError(errno.EISDIR, "Is a directory", path)
            handle = _FakeRemoteFile(self, path, mode, b"")
        else:
            attr = self.entries.get(path)
            if attr is None:
                raise FileNotFoundError(errno.ENOENT, "No such file", path)
            if stat.S_ISDIR(attr.st_mode):
                raise OSError(errno.EISDIR, "Is a directory", path)
            handle = _FakeRemoteFile(self, path, mode, self.files_data.get(path, b""))
        self.open_handles.append(handle)
        return handle

    def utime(self, path: str, times: tuple[float, float]) -> None:
        self.utime_calls.append((path, times))

    def chmod(self, path: str, mode: int) -> None:
        path = posixpath.normpath(path)
        attr = self.entries.get(path)
        if attr is None:
            raise FileNotFoundError(errno.ENOENT, "No such file", path)
        attr.st_mode = stat.S_IFMT(attr.st_mode) | (int(mode) & 0o7777)
        self.chmod_calls.append((path, int(mode)))


class _CancelOnNthCheck:
    """Duck-typed замена threading.Event: «устанавливается» на N-й проверке."""

    def __init__(self, nth: int) -> None:
        self.nth = nth
        self.checks = 0

    def is_set(self) -> bool:
        self.checks += 1
        return self.checks >= self.nth


class FakeSSH:
    """Поддельный DeckSSH для проверки DeckOps без сети."""

    def __init__(self, home: str = "/home/deck") -> None:
        self.home = home
        self.commands: list[str] = []
        self.responses: list[object] = []
        self.downloads: list[tuple[str, str, bool]] = []

    def home_dir(self) -> str:
        return self.home

    def exec(self, command: str, timeout: float | None = None) -> CommandResult:
        self.commands.append(command)
        item = self.responses.pop(0) if self.responses else CommandResult(command, "", "", 0)
        if isinstance(item, BaseException):
            raise item
        return item  # type: ignore[return-value]

    def download_file(
        self,
        remote_path: str,
        local_path: str,
        progress=None,
        cancel_event=None,
        resume: bool = True,
    ) -> None:
        self.downloads.append((remote_path, local_path, resume))
        os.makedirs(os.path.dirname(local_path), exist_ok=True)
        with open(local_path, "wb") as fh:
            fh.write(b"fake-image-data")


# ===========================================================================
# 1. Импорт и публичный API
# ===========================================================================

class TestPackageAPI(unittest.TestCase):
    def test_core_exports(self) -> None:
        # v1-экспорты (обязаны сохраняться)
        expected_v1 = {
            "DeckSSH",
            "DeckOps",
            "CommandResult",
            "RemoteEntry",
            "ProgressCallback",
            "Profile",
            "ProfileStore",
            "DeckSSHError",
            "DeckConnectionError",
            "TransferCancelled",
        }
        # v2-экспорты из SPEC §1.13
        expected_v2 = {
            "SteamGame",
            "parse_vdf",
            "parse_acf",
            "list_games",
            "launch_game",
            "total_size",
            "DeckMonitor",
            "DiskAnalyzer",
            "DiskCategory",
            "DiskEntry",
            "ProcessInfo",
            "ProcessManager",
            "parse_ps_output",
            "NetInterface",
            "NetworkInfo",
            "hash_local",
            "hash_remote",
            "extract_remote",
            "compress_remote",
            "read_remote_text",
            "write_remote_text",
            "generate_ed25519_keypair",
            "deploy_public_key",
            "Snippet",
            "SnippetStore",
            "detect_local_ipv4",
            "scan_ssh_hosts",
            "build_magic_packet",
            "send_magic_packet",
        }
        # v3-экспорты из SPEC_v4.md §1
        expected_v3 = {
            "ScreenStreamer",
            "SCREEN_TMP_PATH",
            "DiskChild",
            "parse_children_output",
            "HealthCheck",
            "HealthReport",
            "HealthChecker",
            "build_report_text",
        }
        # v3.1-экспорты из SPEC_v5.md §1
        expected_v31 = {
            "RemoteInput",
            "GAMEPAD_BUTTONS",
            "GAMEPAD_AXES",
            "SteamStoreError",
            "StoreItem",
            "InstallStatus",
            "parse_appid",
            "store_search",
            "app_details",
            "build_install_url",
            "build_uninstall_url",
            "remote_install",
            "remote_uninstall",
            "parse_install_status",
            "get_install_status",
        }
        # v3.2-экспорты: SPEC_v6 §1.1–1.2 (настройки, SteamGridDB) + SPEC_v7 §1 (моды)
        expected_v32 = {
            # settings
            "SettingsStore",
            # SteamGridDB
            "SteamGridDBError",
            "SGDBGame",
            "SGDBArt",
            "sgdb_search_games",
            "sgdb_get_grids",
            "sgdb_get_heroes",
            "sgdb_get_logos",
            "sgdb_get_icons",
            "sgdb_download_art",
            "sgdb_fetch_art_pack",
            "sgdb_upload_art_pack",
            # универсальные моды (SPEC_v7 §1; без Modrinth/Prism)
            "ModsError",
            "NexusGame",
            "NexusMod",
            "nexus_search_games",
            "nexus_search_mods",
            "nexus_mod_details",
            "nexus_mod_url",
            "clean_bbcode_description",
            "ModInstallRecord",
            "ModInstallStore",
            "find_7zip",
            "safe_extract_archive",
            "install_mod_archive",
            "uninstall_mod_record",
            "find_latest_downloaded_archive",
            "target_presets_for",
        }
        # v3.2: Non-Steam ярлыки Steam (shortcuts.vdf) в списке игр
        expected_v32_games = {
            "parse_shortcuts_vdf",
            "collect_non_steam_games",
            "list_non_steam_games",
            "SHORTCUT_STATS_MARKER",
            "shortcut_stats_path",
            "build_shortcut_stats_command",
            "parse_shortcut_stats",
            "fetch_shortcut_stats",
        }
        # v3.3: автодетект папки установки модов (SPEC_v8 §1)
        expected_v33 = {
            "ModTargetSuggestion",
            "build_target_scan_command",
            "parse_target_scan",
            "suggest_mod_target",
            "detect_mod_target",
        }
        # v4.0: безопасные моды (SPEC_v11 §1.1), Thunderstore (§1.2), GE-Proton (§1.3),
        # сохранения (SPEC_v12 §1.1), microSD/перенос (SPEC_v12 §1.2)
        expected_v40 = {
            # mods: preview / backup / rollback
            "ModConflict",
            "ModInstallPreview",
            "preview_mod_archive",
            # thunderstore
            "ThunderstoreError",
            "TSCommunity",
            "TSVersion",
            "TSPackage",
            "TSInstallStep",
            "BEPINEX_PACK_NAMES",
            "ts_list_communities",
            "ts_find_community",
            "ts_list_packages",
            "ts_get_package",
            "ts_filter_packages",
            "ts_is_bepinex_pack",
            "ts_install_plan",
            "ts_download_package",
            "TSArchiveLayout",
            "ts_archive_layout",
            # proton
            "ProtonError",
            "ProtonTool",
            "ProtonRelease",
            "list_proton_tools",
            "get_proton_mapping",
            "proton_latest_release",
            "download_ge_proton",
            "install_ge_proton_from_file",
            "remove_proton_tool",
            # saves
            "SavesError",
            "SaveCandidate",
            "SaveSource",
            "SaveBackup",
            "default_saves_root",
            "build_saves_scan_command",
            "parse_saves_scan",
            "list_save_candidates",
            "list_save_backups",
            "delete_save_backup",
            "create_save_backup",
            "restore_save_backup",
            # storage
            "StorageError",
            "StorageDevice",
            "build_storage_scan_command",
            "parse_storage_scan",
            "list_storage_devices",
            "eject_storage_device",
            "list_steam_libraries",
            "games_on_device",
            "library_on_device",
            "GameTransferPlan",
            "GameTransferResult",
            "plan_game_transfer",
            "transfer_game",
        }
        # v4.1: FPS-метр (SPEC_v13 §1.1), Deck Verified и пресеты UE (§1.2)
        expected_v41 = {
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
            "DVReport",
            "DVGame",
            "parse_target_fps",
            "deck_verified_reports",
            "parse_sharedeck_html",
            "sharedeck_html_matches_appid",
            "sharedeck_reports",
            "community_reports",
            "community_reports_all",
            "steamdeckhq_reports",
            "steamfps_reports",
            "resolve_steam_appid_by_name",
            "clear_community_cache",
            "DeckTool",
            "DeckToolStatus",
            "DeckToolsError",
            "build_detect_command",
            "build_install_command",
            "detect_tools",
            "get_tool",
            "install_tool",
            "list_tools",
            "parse_detect_output",
            "GameSettingsError",
            "GameSettingsFile",
            "SettingsChange",
            "SettingsPreset",
            "preview_ue_preset",
            "ue_presets",
            "find_game_settings",
            "game_process_running",
            "read_game_settings",
            "backup_path_for",
            "ue_preset_state",
            "apply_ue_preset",
            "restore_ue_settings",
        }
        # v4.2: произвольные значения UE-настроек и пресеты из отчётов сообщества
        expected_v42 = {
            "normalize_ue_values",
            "preview_ue_values",
            "apply_ue_values",
            "CommunityPreset",
            "build_community_presets",
            "level_from_preset_name",
            "make_values",
            "parse_fps_limit",
            "parse_quality_settings_text",
            "parse_resolution_percent",
        }
        expected_all = (
            expected_v1
            | expected_v2
            | expected_v3
            | expected_v31
            | expected_v32
            | expected_v32_games
            | expected_v33
            | expected_v40
            | expected_v41
            | expected_v42
        )
        self.assertEqual(set(core.__all__), expected_all)
        self.assertEqual(len(core.__all__), 215)
        for name in expected_all:
            self.assertTrue(hasattr(core, name), f"core.{name} отсутствует")
        # Modrinth/Prism-имя из отменённой части SPEC_v6 в API отсутствовать
        for removed in (
            "ModrinthError",
            "PrismInstance",
            "ModProject",
            "ModVersion",
            "InstalledMod",
            "find_prism_instances",
            "modrinth_search",
            "install_version",
            "list_installed_mods",
            "delete_mod",
        ):
            self.assertFalse(hasattr(core, removed), f"core.{removed} не должен экспортироваться")

    def test_core_reexports_are_same_objects(self) -> None:
        self.assertIs(core.DeckSSH, ssh_client_module.DeckSSH)
        self.assertIs(core.CommandResult, ssh_client_module.CommandResult)
        self.assertIs(core.RemoteEntry, ssh_client_module.RemoteEntry)
        self.assertIs(core.TransferCancelled, ssh_client_module.TransferCancelled)
        self.assertIs(core.Profile, profiles_module.Profile)
        self.assertIs(core.ProfileStore, profiles_module.ProfileStore)
        self.assertIs(core.DeckOps, deck_ops_module.DeckOps)
        self.assertIs(core.SettingsStore, settings_module.SettingsStore)
        self.assertIs(core.SteamGridDBError, steamgriddb_module.SteamGridDBError)
        self.assertIs(core.SGDBGame, steamgriddb_module.SGDBGame)
        self.assertIs(core.ModsError, mods_module.ModsError)
        self.assertIs(core.NexusMod, mods_module.NexusMod)
        self.assertIs(core.ModInstallStore, mods_module.ModInstallStore)

    def test_exception_hierarchy(self) -> None:
        self.assertTrue(issubclass(DeckSSHError, Exception))
        self.assertTrue(issubclass(DeckConnectionError, DeckSSHError))
        self.assertTrue(issubclass(TransferCancelled, DeckSSHError))
        self.assertFalse(issubclass(DeckConnectionError, TransferCancelled))

    def test_progress_callback_alias_exists(self) -> None:
        self.assertIsNotNone(ProgressCallback)


# ===========================================================================
# 2. Модели данных
# ===========================================================================

class TestDataclasses(unittest.TestCase):
    def test_command_result_fields_and_ok(self) -> None:
        result = CommandResult(command="uname -a", stdout="Linux\n", stderr="", exit_code=0)
        self.assertTrue(result.ok)
        self.assertEqual(
            [f.name for f in dataclasses.fields(CommandResult)],
            ["command", "stdout", "stderr", "exit_code"],
        )
        self.assertEqual(
            dataclasses.asdict(result),
            {"command": "uname -a", "stdout": "Linux\n", "stderr": "", "exit_code": 0},
        )
        failed = CommandResult("false", "", "err", 1)
        self.assertFalse(failed.ok)
        self.assertFalse(CommandResult("x", "", "", -1).ok)
        # Позиционное создание и сравнение
        self.assertEqual(CommandResult("a", "b", "c", 2), CommandResult(command="a", stdout="b", stderr="c", exit_code=2))

    def test_remote_entry_defaults_and_serialization(self) -> None:
        entry = RemoteEntry(
            name="file.txt",
            path="/home/deck/file.txt",
            is_dir=False,
            is_link=False,
            size=123,
            mtime=1700000000.5,
        )
        self.assertEqual(entry.mode, 0)
        self.assertIsInstance(entry.size, int)
        self.assertEqual(
            dataclasses.asdict(entry),
            {
                "name": "file.txt",
                "path": "/home/deck/file.txt",
                "is_dir": False,
                "is_link": False,
                "size": 123,
                "mtime": 1700000000.5,
                "mode": 0,
            },
        )
        full = RemoteEntry("dir", "/home/deck/dir", True, False, 0, 1.0, 0o40755)
        self.assertEqual(full.mode, 0o40755)
        self.assertEqual(
            [f.name for f in dataclasses.fields(RemoteEntry)],
            ["name", "path", "is_dir", "is_link", "size", "mtime", "mode"],
        )


# ===========================================================================
# 3. DeckSSH: базовые проверки без сети
# ===========================================================================

class TestDeckSSHBasics(unittest.TestCase):
    def test_constructor_defaults(self) -> None:
        ssh = DeckSSH("steamdeck.local")
        self.assertEqual(ssh.host, "steamdeck.local")
        self.assertEqual(ssh.port, 22)
        self.assertEqual(ssh.username, "deck")
        self.assertIsNone(ssh.password)
        self.assertIsNone(ssh.key_filename)
        self.assertEqual(ssh.timeout, 15.0)
        self.assertEqual(ssh.keepalive, 15)
        self.assertFalse(ssh.connected)

    def test_constructor_keeps_cyrillic_password(self) -> None:
        ssh = DeckSSH(
            "192.168.1.10",
            port=2222,
            username="user",
            password="Пароль-Кириллица-42",
            key_filename=r"C:\keys\id_ed25519",
            timeout=5.0,
            keepalive=30,
        )
        self.assertEqual(ssh.password, "Пароль-Кириллица-42")
        self.assertEqual(ssh.port, 2222)
        self.assertEqual(ssh.username, "user")
        self.assertEqual(ssh.key_filename, r"C:\keys\id_ed25519")
        self.assertEqual(ssh.timeout, 5.0)
        self.assertEqual(ssh.keepalive, 30)

    def test_disconnect_without_connection_is_safe(self) -> None:
        ssh = DeckSSH("steamdeck.local")
        ssh.disconnect()
        ssh.disconnect()
        self.assertFalse(ssh.connected)

    def test_operations_require_connection(self) -> None:
        ssh = DeckSSH("steamdeck.local")
        with self.assertRaises(DeckConnectionError):
            ssh.exec("uname -a")
        with self.assertRaises(DeckConnectionError):
            ssh.home_dir()
        with self.assertRaises(DeckConnectionError):
            ssh.list_dir("/home/deck")
        with self.assertRaises(DeckConnectionError):
            ssh.mkdir("/home/deck/new")
        with self.assertRaises(DeckConnectionError):
            ssh.delete("/home/deck/file.txt")
        with self.assertRaises(DeckConnectionError):
            ssh.rename("/home/deck/a", "/home/deck/b")

    def test_upload_missing_local_file_raises(self) -> None:
        ssh = DeckSSH("steamdeck.local")
        with self.assertRaises(DeckSSHError) as ctx:
            ssh.upload_file("/no/such/file.bin", "/home/deck/file.bin")
        self.assertIn("не найден", str(ctx.exception).lower())

    def test_download_empty_paths_raise(self) -> None:
        ssh = DeckSSH("steamdeck.local")
        with self.assertRaises(DeckSSHError):
            ssh.download_file("", "/tmp/x")
        with self.assertRaises(DeckSSHError):
            ssh.download_file("/home/deck/x", "")

    def test_connect_validates_parameters_before_network(self) -> None:
        with self.assertRaises(DeckConnectionError):
            DeckSSH("").connect()
        with self.assertRaises(DeckConnectionError):
            DeckSSH("   ").connect()
        with self.assertRaises(DeckConnectionError):
            DeckSSH("host", port="not-a-port").connect()
        with self.assertRaises(DeckConnectionError):
            DeckSSH("host", port=70000).connect()
        with self.assertRaises(DeckConnectionError):
            DeckSSH("host", username="").connect()
        with self.assertRaises(DeckConnectionError):
            DeckSSH("host", key_filename=r"C:\definitely\no\such\key").connect()


class _FakeChannel:
    """Эмулятор paramiko.Channel для проверки DeckSSH.exec без сети."""

    def __init__(
        self,
        stdout_chunks: list[bytes] | None = None,
        stderr_chunks: list[bytes] | None = None,
        exit_code: int = 0,
        never_finishes: bool = False,
    ) -> None:
        self.outbox = list(stdout_chunks or [])
        self.errbox = list(stderr_chunks or [])
        self.exit_code = exit_code
        self.never_finishes = never_finishes
        self.closed = False
        self.executed: str | None = None
        self.timeout: float | None = None
        self.close_calls = 0

    def settimeout(self, timeout: float | None) -> None:
        self.timeout = timeout

    def exec_command(self, command: str) -> None:
        self.executed = command

    def recv_ready(self) -> bool:
        return bool(self.outbox)

    def recv(self, size: int) -> bytes:
        return self.outbox.pop(0) if self.outbox else b""

    def recv_stderr_ready(self) -> bool:
        return bool(self.errbox)

    def recv_stderr(self, size: int) -> bytes:
        return self.errbox.pop(0) if self.errbox else b""

    def exit_status_ready(self) -> bool:
        return not self.outbox and not self.errbox and not self.never_finishes

    def recv_exit_status(self) -> int:
        return self.exit_code

    def close(self) -> None:
        self.closed = True
        self.close_calls += 1


class _FakeTransport:
    def __init__(self, channel: _FakeChannel) -> None:
        self.channel = channel
        self.active = True
        self.open_session_calls: list[float | None] = []
        self.keepalive: int | None = None

    def is_active(self) -> bool:
        return self.active

    def open_session(self, timeout: float | None = None) -> _FakeChannel:
        self.open_session_calls.append(timeout)
        return self.channel

    def set_keepalive(self, interval: int) -> None:
        self.keepalive = interval


class _FakeClient:
    def __init__(self, transport: _FakeTransport) -> None:
        self.transport = transport
        self.closed = False

    def get_transport(self) -> _FakeTransport:
        return self.transport

    def close(self) -> None:
        self.closed = True


class TestDeckSSHConnectionAndExec(unittest.TestCase):
    def _patched_client(self, connect_side_effect=None, connect_return=None):
        client = mock.MagicMock()
        if connect_side_effect is not None:
            client.connect.side_effect = connect_side_effect
        else:
            client.connect.return_value = connect_return
        transport = mock.MagicMock()
        transport.is_active.return_value = True
        client.get_transport.return_value = transport
        return client

    def test_connect_auth_error_maps_to_connection_error(self) -> None:
        client = self._patched_client(
            connect_side_effect=paramiko.AuthenticationException("Authentication failed.")
        )
        with mock.patch.object(ssh_client_module.paramiko, "SSHClient", return_value=client):
            with self.assertRaises(DeckConnectionError) as ctx:
                DeckSSH("192.168.1.10", password="неверный").connect()
        message = str(ctx.exception)
        self.assertIn("аутентификац", message.lower())
        self.assertIn("192.168.1.10", message)
        client.close.assert_called()
        # Пароль передан в paramiko без искажений
        _, kwargs = client.connect.call_args
        self.assertEqual(kwargs["password"], "неверный")
        self.assertFalse(kwargs["look_for_keys"])
        self.assertFalse(kwargs["allow_agent"])

    def test_connect_timeout_message(self) -> None:
        client = self._patched_client(connect_side_effect=socket.timeout("timed out"))
        with mock.patch.object(ssh_client_module.paramiko, "SSHClient", return_value=client):
            with self.assertRaises(DeckConnectionError) as ctx:
                DeckSSH("deck.local", timeout=3.0).connect()
        self.assertIn("время ожидания", str(ctx.exception).lower())
        self.assertIn("3 с", str(ctx.exception))

    def test_connect_refused_message(self) -> None:
        error = paramiko.ssh_exception.NoValidConnectionsError(
            {("192.168.1.10", 22): ConnectionRefusedError()}
        )
        client = self._patched_client(connect_side_effect=error)
        with mock.patch.object(ssh_client_module.paramiko, "SSHClient", return_value=client):
            with self.assertRaises(DeckConnectionError) as ctx:
                DeckSSH("192.168.1.10").connect()
        self.assertIn("не удалось подключиться", str(ctx.exception).lower())

    def test_connect_success_and_disconnect(self) -> None:
        client = self._patched_client()
        with mock.patch.object(ssh_client_module.paramiko, "SSHClient", return_value=client):
            ssh = DeckSSH("deck.local", keepalive=20)
            ssh.connect()
            self.assertTrue(ssh.connected)
            client.connect.assert_called_once()
            _, kwargs = client.connect.call_args
            self.assertEqual(kwargs["hostname"], "deck.local")
            self.assertEqual(kwargs["port"], 22)
            self.assertEqual(kwargs["username"], "deck")
            self.assertEqual(kwargs["timeout"], 15.0)
            self.assertEqual(kwargs["banner_timeout"], 15.0)
            self.assertEqual(kwargs["auth_timeout"], 15.0)
            client.get_transport.return_value.set_keepalive.assert_called_once_with(20)
            ssh.disconnect()
            client.close.assert_called_once()
            self.assertFalse(ssh.connected)

    def test_connect_with_key_filename(self) -> None:
        client = self._patched_client()
        with tempfile.TemporaryDirectory() as tmp:
            key_path = os.path.join(tmp, "id_ed25519")
            Path(key_path).write_text("fake key", encoding="utf-8")
            with mock.patch.object(ssh_client_module.paramiko, "SSHClient", return_value=client):
                ssh = DeckSSH("deck.local", username="deck", key_filename=key_path)
                ssh.connect()
        _, kwargs = client.connect.call_args
        self.assertEqual(kwargs["key_filename"], key_path)
        self.assertNotIn("password", kwargs)

    def test_disconnect_closes_resources_and_ignores_errors(self) -> None:
        ssh = DeckSSH("deck.local")
        sftp, client = mock.MagicMock(), mock.MagicMock()
        ssh._sftp = sftp
        ssh._client = client
        ssh._home_dir = "/home/deck"
        ssh.disconnect()
        sftp.close.assert_called_once()
        client.close.assert_called_once()
        self.assertIsNone(ssh._sftp)
        self.assertIsNone(ssh._client)
        self.assertIsNone(ssh._home_dir)

        ssh._sftp = mock.MagicMock()
        ssh._sftp.close.side_effect = RuntimeError("sftp close failed")
        ssh._client = mock.MagicMock()
        ssh._client.close.side_effect = RuntimeError("client close failed")
        ssh.disconnect()  # не должно выбрасывать
        self.assertIsNone(ssh._client)

    def _exec_ssh(self, channel: _FakeChannel) -> tuple[DeckSSH, _FakeTransport]:
        transport = _FakeTransport(channel)
        ssh = DeckSSH("deck.local")
        ssh._client = _FakeClient(transport)
        return ssh, transport

    def test_exec_collects_stdout_stderr_and_exit_code(self) -> None:
        channel = _FakeChannel(
            stdout_chunks=[b"hello ", "мир".encode("utf-8"), b"\xff"],
            stderr_chunks=[b"oops"],
            exit_code=3,
        )
        ssh, transport = self._exec_ssh(channel)
        result = ssh.exec("some command", timeout=5.0)
        self.assertEqual(result.command, "some command")
        self.assertEqual(result.stdout, "hello мир\ufffd")
        self.assertEqual(result.stderr, "oops")
        self.assertEqual(result.exit_code, 3)
        self.assertFalse(result.ok)
        self.assertEqual(channel.executed, "some command")
        self.assertEqual(channel.timeout, 5.0)
        self.assertEqual(transport.open_session_calls, [5.0])
        self.assertTrue(channel.closed)

    def test_exec_ok(self) -> None:
        channel = _FakeChannel(stdout_chunks=[b"ok\n"], exit_code=0)
        ssh, _ = self._exec_ssh(channel)
        result = ssh.exec("printf ok")
        self.assertTrue(result.ok)
        self.assertEqual(result.stdout, "ok\n")
        self.assertEqual(result.stderr, "")
        self.assertIsNone(channel.timeout)

    def test_exec_timeout_raises(self) -> None:
        channel = _FakeChannel(never_finishes=True)
        ssh, _ = self._exec_ssh(channel)
        with self.assertRaises(DeckSSHError) as ctx:
            ssh.exec("sleep 100", timeout=0.05)
        self.assertIn("время ожидания", str(ctx.exception).lower())
        self.assertTrue(channel.closed)

    def test_exec_without_client_raises_connection_error(self) -> None:
        ssh = DeckSSH("deck.local")
        with self.assertRaises(DeckConnectionError):
            ssh.exec("true")


# ===========================================================================
# 4. Троттлинг прогресса
# ===========================================================================

class TestProgressTracker(unittest.TestCase):
    def test_throttling_and_forced_final_emit(self) -> None:
        now = [100.0]
        calls: list[tuple[int, int, float]] = []
        tracker = _ProgressTracker(
            lambda *a: calls.append(a), 1000, interval=0.2, clock=lambda: now[0]
        )
        tracker.emit(0)          # t=100.00 — первый вызов проходит
        now[0] = 100.05
        tracker.emit(100)        # подавлен
        now[0] = 100.10
        tracker.emit(200)        # подавлен
        now[0] = 100.19
        tracker.emit(300)        # подавлен
        now[0] = 100.21
        tracker.emit(400)        # проходит (прошло 0.21 с)
        now[0] = 100.22
        tracker.emit(500)        # подавлен
        tracker.emit(500, force=True)  # принудительный финальный вызов проходит

        self.assertEqual([c[0] for c in calls], [0, 400, 500])
        for transferred, total, speed in calls:
            self.assertEqual(total, 1000)
            self.assertGreaterEqual(speed, 0.0)
        self.assertEqual(calls[0][2], 0.0)
        self.assertAlmostEqual(calls[1][2], 400 / 0.21, places=3)

    def test_no_callback_is_noop(self) -> None:
        tracker = _ProgressTracker(None, 10, clock=lambda: 1.0)
        tracker.emit(5)
        tracker.emit(10, force=True)

    def test_callback_errors_are_swallowed(self) -> None:
        def bad_callback(*_args) -> None:
            raise RuntimeError("boom")

        tracker = _ProgressTracker(bad_callback, 10, clock=lambda: 1.0)
        tracker.emit(0)                 # не должно выбрасывать
        tracker.emit(10, force=True)    # не должно выбрасывать

    def test_five_emits_per_second_upper_bound(self) -> None:
        now = [0.0]
        calls: list[int] = []
        tracker = _ProgressTracker(lambda *a: calls.append(a[0]), 10_000, interval=0.2, clock=lambda: now[0])
        for i in range(1, 201):  # 200 шагов по 5 мс = 1 секунда
            now[0] = i * 0.005
            tracker.emit(i * 50)
        # Первый вызов + не более 5 вызовов за секунду (t=0.2, 0.4, 0.6, 0.8, 1.0)
        self.assertLessEqual(len(calls), 6)


# ===========================================================================
# 5. Profile и ProfileStore
# ===========================================================================

class TestProfile(unittest.TestCase):
    def test_defaults(self) -> None:
        profile = Profile(name="Мой Deck")
        self.assertEqual(profile.host, "steamdeck.local")
        self.assertEqual(profile.port, 22)
        self.assertEqual(profile.username, "deck")
        self.assertEqual(profile.auth_mode, "password")
        self.assertEqual(profile.key_filename, "")
        self.assertFalse(profile.save_password)
        self.assertEqual(profile.password_blob, "")
        self.assertIsNone(profile.password)

    def test_dict_roundtrip(self) -> None:
        original = Profile(
            name="Домашний Deck",
            host="192.168.1.42",
            port=2222,
            username="gamer",
            auth_mode="key",
            key_filename=r"C:\Users\me\.ssh\deck_key",
            save_password=False,
        )
        data = original.to_dict()
        self.assertEqual(
            list(data.keys()),
            [
                "name",
                "host",
                "port",
                "username",
                "auth_mode",
                "key_filename",
                "save_password",
                "password_blob",
                "mac",
            ],
        )
        self.assertEqual(data["mac"], "")
        self.assertEqual(Profile.from_dict(data), original)

    def test_blob_not_serialized_when_save_password_false(self) -> None:
        profile = Profile(name="X", password_blob="QUJD", save_password=False)
        self.assertEqual(profile.to_dict()["password_blob"], "")
        profile.save_password = True
        self.assertEqual(profile.to_dict()["password_blob"], "QUJD")

    def test_from_dict_coerces_and_validates(self) -> None:
        with self.assertRaises(ValueError):
            Profile.from_dict("not a dict")  # type: ignore[arg-type]
        with self.assertRaises(ValueError):
            Profile.from_dict({"host": "x"})
        with self.assertRaises(ValueError):
            Profile.from_dict({"name": "   "})

        profile = Profile.from_dict(
            {
                "name": "  Deck  ",
                "host": "",
                "port": "not-int",
                "username": None,
                "auth_mode": "KEY",
                "key_filename": "id_rsa",
                "save_password": True,
                "password_blob": "  QUJD  ",
            }
        )
        self.assertEqual(profile.name, "Deck")
        self.assertEqual(profile.host, "steamdeck.local")
        self.assertEqual(profile.port, 22)
        self.assertEqual(profile.username, "deck")
        self.assertEqual(profile.auth_mode, "key")
        self.assertEqual(profile.key_filename, "id_rsa")
        self.assertTrue(profile.save_password)
        self.assertEqual(profile.password_blob, "QUJD")

        bounded = Profile.from_dict({"name": "A", "port": 99999, "auth_mode": "magic"})
        self.assertEqual(bounded.port, 22)
        self.assertEqual(bounded.auth_mode, "password")

        no_blob = Profile.from_dict({"name": "A", "save_password": False, "password_blob": "QUJD"})
        self.assertEqual(no_blob.password_blob, "")

        str_bool = Profile.from_dict({"name": "A", "save_password": "true"})
        self.assertTrue(str_bool.save_password)
        str_bool2 = Profile.from_dict({"name": "A", "save_password": "false"})
        self.assertFalse(str_bool2.save_password)

    def test_password_without_dpapi_does_not_fail(self) -> None:
        profile = Profile(name="X")
        with mock.patch.object(profiles_module, "_IS_WINDOWS", False), mock.patch.object(
            profiles_module, "_crypt32", None
        ):
            profile.password = "секрет"
            self.assertEqual(profile.password_blob, "")
            self.assertIsNone(profile.password)
            profile.password = ""
            self.assertEqual(profile.password_blob, "")
            profile.password = None
            self.assertEqual(profile.password_blob, "")

    def test_corrupted_password_blob_returns_none(self) -> None:
        profile = Profile(name="X", save_password=True)
        profile.password_blob = "не-base64!!!"
        self.assertIsNone(profile.password)
        profile.password_blob = base64.b64encode(b"this is not a DPAPI blob").decode("ascii")
        self.assertIsNone(profile.password)

    @unittest.skipUnless(HAS_DPAPI, "Windows DPAPI недоступен")
    def test_dpapi_password_roundtrip(self) -> None:
        secret = "Пароль-Δ-123!@#$%^&*()_+"
        profile = Profile(name="Deck", save_password=True)
        profile.password = secret
        self.assertTrue(profile.password_blob)
        raw = base64.b64decode(profile.password_blob.encode("ascii"), validate=True)
        self.assertNotIn(secret.encode("utf-8"), raw)
        self.assertNotIn(b"123", raw)
        self.assertEqual(profile.password, secret)

        # Повторное шифрование того же пароля даёт новый blob (случайная соль DPAPI)
        first_blob = profile.password_blob
        profile.password = secret
        self.assertEqual(profile.password, secret)
        self.assertNotEqual(first_blob, profile.password_blob)

        profile.password = ""
        self.assertEqual(profile.password_blob, "")
        self.assertIsNone(profile.password)

        profile.password = "второй"
        self.assertEqual(profile.password, "второй")
        profile.password = None
        self.assertEqual(profile.password_blob, "")
        self.assertIsNone(profile.password)


class TestProfileStore(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = self._tmp.name
        self.path = os.path.join(self.dir, "nested", "SteamDeckManager", "profiles.json")
        self.store = ProfileStore(self.path)

    def _raw_text(self) -> str:
        return Path(self.store.path).read_text(encoding="utf-8")

    def test_default_path_uses_appdata(self) -> None:
        with mock.patch.dict(os.environ, {"APPDATA": self.dir}):
            store = ProfileStore()
            self.assertEqual(
                store.path,
                os.path.abspath(os.path.join(self.dir, "SteamDeckManager", "profiles.json")),
            )
            self.assertEqual(
                profiles_module.default_profile_path(),
                os.path.join(self.dir, "SteamDeckManager", "profiles.json"),
            )
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("APPDATA", None)
            self.assertEqual(
                profiles_module.default_profile_path(),
                os.path.join(
                    os.path.expanduser("~"),
                    "AppData",
                    "Roaming",
                    "SteamDeckManager",
                    "profiles.json",
                ),
            )

    def test_store_path_is_absolute(self) -> None:
        relative = ProfileStore(os.path.join("some", "profiles.json"))
        self.assertTrue(os.path.isabs(relative.path))
        self.assertTrue(relative.path.endswith(os.path.join("some", "profiles.json")))

    def test_load_missing_file_returns_default_profile(self) -> None:
        self.assertFalse(os.path.exists(self.store.path))
        profiles = self.store.load()
        self.assertEqual(len(profiles), 1)
        default = profiles[0]
        self.assertEqual(default.name, "Steam Deck")
        self.assertEqual(default.host, "steamdeck.local")
        self.assertEqual(default.username, "deck")
        self.assertEqual(default.port, 22)
        self.assertEqual(default.auth_mode, "password")
        self.assertFalse(default.save_password)
        self.assertEqual(default.password_blob, "")
        # load не создаёт файл
        self.assertFalse(os.path.exists(self.store.path))

    def test_save_creates_dirs_and_roundtrip_without_password(self) -> None:
        profiles = [
            Profile(
                name="Мой Deck",
                host="192.168.1.50",
                port=2222,
                username="deck",
                auth_mode="key",
                key_filename=r"C:\keys\deck_ed25519",
                save_password=False,
            ),
            Profile(name="Steam Deck"),
            Profile(name="English Name", host="deck.local", port=22),
        ]
        self.store.save(profiles)
        self.assertTrue(os.path.isfile(self.store.path))

        loaded = self.store.load()
        self.assertEqual(loaded, profiles)
        for profile in loaded:
            self.assertIsNone(profile.password)
            self.assertEqual(profile.password_blob, "")

        # Файл — UTF-8 без BOM, кириллица не экранируется
        raw_bytes = Path(self.store.path).read_bytes()
        self.assertFalse(raw_bytes.startswith(b"\xef\xbb\xbf"))
        raw_text = raw_bytes.decode("utf-8")
        self.assertIn("Мой Deck", raw_text)
        self.assertNotIn("\\u041c", raw_text)
        payload = json.loads(raw_text)
        self.assertEqual(payload["version"], 1)
        self.assertEqual(len(payload["profiles"]), 3)
        self.assertEqual(payload["profiles"][0]["name"], "Мой Deck")

    def test_save_is_atomic_and_cleans_temp_files(self) -> None:
        self.store.save([Profile(name="Первый")])
        self.store.save([Profile(name="Второй")])
        files = os.listdir(os.path.dirname(self.store.path))
        self.assertEqual(files, ["profiles.json"])
        raw = self._raw_text()
        self.assertIn("Второй", raw)
        self.assertNotIn("Первый", raw)

    def test_failed_replace_keeps_old_file_and_removes_temp(self) -> None:
        self.store.save([Profile(name="Старый")])
        with mock.patch.object(profiles_module.os, "replace", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                self.store.save([Profile(name="Новый")])
        files = os.listdir(os.path.dirname(self.store.path))
        self.assertEqual(files, ["profiles.json"])
        self.assertEqual([p.name for p in self.store.load()], ["Старый"])

    def test_save_and_load_empty_list(self) -> None:
        self.store.save([])
        self.assertEqual(self.store.load(), [])

    def test_corrupted_json_returns_default(self) -> None:
        os.makedirs(os.path.dirname(self.store.path), exist_ok=True)
        for broken in (
            "{not valid json",
            "",
            "null",
            "42",
            '"string"',
            '{"foo": "bar"}',
            '{"profiles": "not-a-list"}',
            '{"profiles": [1, 2, 3]}',
            '{"profiles": [{"host": "x"}]}',
            '[{"name": ""}]',
        ):
            with self.subTest(broken=broken):
                Path(self.store.path).write_text(broken, encoding="utf-8")
                loaded = self.store.load()
                self.assertEqual(len(loaded), 1)
                self.assertEqual(loaded[0].name, "Steam Deck")

    def test_load_plain_list_format_and_skip_invalid_entries(self) -> None:
        data = [
            {"name": "Первый", "host": "10.0.0.1", "port": 22},
            "garbage",
            {"name": ""},
            {"name": "Второй", "port": "oops", "save_password": False, "password_blob": "QUJD"},
            {"name": "Первый", "host": "duplicate"},
            {"name": "Третий", "save_password": True, "password_blob": "QUJD"},
        ]
        os.makedirs(os.path.dirname(self.store.path), exist_ok=True)
        Path(self.store.path).write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        loaded = self.store.load()
        self.assertEqual([p.name for p in loaded], ["Первый", "Второй", "Третий"])
        self.assertEqual(loaded[0].host, "10.0.0.1")
        self.assertEqual(loaded[1].port, 22)
        self.assertEqual(loaded[1].password_blob, "")
        self.assertEqual(loaded[2].password_blob, "QUJD")

    def test_load_utf8_bom(self) -> None:
        os.makedirs(os.path.dirname(self.store.path), exist_ok=True)
        payload = {"version": 1, "profiles": [{"name": "С BOM", "host": "h"}]}
        Path(self.store.path).write_bytes(
            b"\xef\xbb\xbf" + json.dumps(payload, ensure_ascii=False).encode("utf-8")
        )
        loaded = self.store.load()
        self.assertEqual([p.name for p in loaded], ["С BOM"])
        self.assertEqual(loaded[0].host, "h")

    def test_upsert_and_delete(self) -> None:
        self.store.save([Profile(name="A", host="h1"), Profile(name="B", host="h2")])

        result = self.store.upsert(Profile(name="C", host="h3"))
        self.assertEqual([p.name for p in result], ["A", "B", "C"])
        self.assertEqual([p.name for p in self.store.load()], ["A", "B", "C"])

        result = self.store.upsert(Profile(name="B", host="new-host"))
        self.assertEqual([p.name for p in result], ["A", "B", "C"])
        loaded = self.store.load()
        self.assertEqual(loaded[1].host, "new-host")
        self.assertEqual(len(loaded), 3)

        result = self.store.delete("A")
        self.assertEqual([p.name for p in result], ["B", "C"])
        self.assertEqual([p.name for p in self.store.load()], ["B", "C"])

        # Удаление несуществующего имени ничего не меняет
        self.assertEqual([p.name for p in self.store.delete("missing")], ["B", "C"])
        # Удаление оставшихся профилей (вплоть до пустого списка)
        self.assertEqual(self.store.delete("B"), [Profile(name="C", host="h3")])
        self.assertEqual(self.store.delete("C"), [])
        self.assertEqual(self.store.load(), [])

    @unittest.skipUnless(HAS_DPAPI, "Windows DPAPI недоступен")
    def test_saved_password_roundtrip_and_not_saved_when_flag_off(self) -> None:
        secret = "СуперПароль-123"
        saved = Profile(name="С паролем", save_password=True)
        saved.password = secret
        self.assertEqual(saved.password, secret)

        no_save = Profile(name="Без сохранения", save_password=False)
        no_save.password = "ДругойСекрет"
        self.assertEqual(no_save.password, "ДругойСекрет")  # в памяти работает

        self.store.save([saved, no_save])
        raw = self._raw_text()
        self.assertIn(saved.password_blob, raw)
        self.assertNotIn(no_save.password_blob, raw)
        self.assertNotIn(secret, raw)
        self.assertNotIn("ДругойСекрет", raw)

        loaded = self.store.load()
        self.assertEqual(len(loaded), 2)
        self.assertEqual(loaded[0].password, secret)
        self.assertTrue(loaded[0].save_password)
        self.assertFalse(loaded[1].save_password)
        self.assertEqual(loaded[1].password_blob, "")
        self.assertIsNone(loaded[1].password)


# ===========================================================================
# 6. DeckSSH: SFTP-операции через FakeSFTP
# ===========================================================================

class TestDeckSSHSFTP(unittest.TestCase):
    def _ssh(self) -> DeckSSH:
        return DeckSSH("steamdeck.local")

    # -- home_dir ----------------------------------------------------------

    def test_home_dir_normalized_and_cached(self) -> None:
        fake = FakeSFTP()
        fake.normalize_result = "/home/deck/"
        ssh = self._ssh()
        with mock.patch.object(ssh, "_get_sftp", return_value=fake):
            self.assertEqual(ssh.home_dir(), "/home/deck")
            self.assertEqual(ssh.home_dir(), "/home/deck")
        self.assertEqual(fake.normalize_calls, 1)

    def test_home_dir_falls_back_to_echo_home(self) -> None:
        fake = FakeSFTP()
        fake.normalize_error = True
        ssh = self._ssh()
        with mock.patch.object(ssh, "_get_sftp", return_value=fake), mock.patch.object(
            ssh, "exec", return_value=CommandResult('printf "%s" "$HOME"', "/home/deck\n", "", 0)
        ) as exec_mock:
            self.assertEqual(ssh.home_dir(), "/home/deck")
        exec_mock.assert_called_once()

    # -- list_dir ----------------------------------------------------------

    def _populate_listing(self, fake: FakeSFTP) -> None:
        fake.add_dir("/home/deck/Documents", mtime=150.0)
        fake.add_dir("/home/deck/.config", mtime=140.0)
        fake.add_file("/home/deck/readme.txt", b"hello", mtime=160.0)
        fake.add_file("/home/deck/Alpha.bin", b"x" * 2048, mtime=170.0)
        fake.add_link(
            "/home/deck/link_to_docs",
            _FakeAttr("Documents", stat.S_IFDIR | 0o755, 4096, 180.0),
            mtime=185.0,
        )
        fake.add_link("/home/deck/broken_link", None, mtime=190.0)
        fake.add_link(
            "/home/deck/link_to_file",
            _FakeAttr("readme.txt", stat.S_IFREG | 0o644, 5, 195.0),
            mtime=196.0,
        )

    def test_list_dir_sorting_and_metadata(self) -> None:
        fake = FakeSFTP()
        self._populate_listing(fake)
        ssh = self._ssh()
        with mock.patch.object(ssh, "_get_sftp", return_value=fake), _connected_patch():
            entries = ssh.list_dir("/home/deck")

        names = [e.name for e in entries]
        self.assertEqual(
            names,
            [
                ".config",
                "Documents",
                "link_to_docs",
                "Pictures",
                "Alpha.bin",
                "broken_link",
                "link_to_file",
                "readme.txt",
            ],
        )
        by_name = {e.name: e for e in entries}

        # Каталоги первыми
        dir_flags = [e.is_dir for e in entries]
        self.assertEqual(dir_flags, sorted(dir_flags, reverse=True))

        docs = by_name["Documents"]
        self.assertTrue(docs.is_dir)
        self.assertFalse(docs.is_link)
        self.assertEqual(docs.size, 0)
        self.assertEqual(docs.path, "/home/deck/Documents")
        self.assertEqual(docs.mtime, 150.0)
        self.assertTrue(stat.S_ISDIR(docs.mode))

        hidden = by_name[".config"]
        self.assertTrue(hidden.is_dir)
        self.assertEqual(hidden.path, "/home/deck/.config")

        readme = by_name["readme.txt"]
        self.assertFalse(readme.is_dir)
        self.assertFalse(readme.is_link)
        self.assertEqual(readme.size, 5)
        self.assertEqual(readme.mtime, 160.0)
        self.assertEqual(readme.path, "/home/deck/readme.txt")
        self.assertTrue(stat.S_ISREG(readme.mode))

        alpha = by_name["Alpha.bin"]
        self.assertEqual(alpha.size, 2048)

        # Симлинк на каталог: is_dir=True, is_link=True, size=0
        link_docs = by_name["link_to_docs"]
        self.assertTrue(link_docs.is_dir)
        self.assertTrue(link_docs.is_link)
        self.assertEqual(link_docs.size, 0)
        self.assertEqual(link_docs.path, "/home/deck/link_to_docs")
        self.assertEqual(link_docs.mtime, 180.0)
        self.assertTrue(stat.S_ISLNK(link_docs.mode))

        # Битая ссылка: не каталог, но ссылка, size=0
        broken = by_name["broken_link"]
        self.assertFalse(broken.is_dir)
        self.assertTrue(broken.is_link)
        self.assertEqual(broken.size, 0)
        self.assertEqual(broken.mtime, 190.0)

        # Ссылка на файл: size=0 (размер для симлинков не показываем)
        link_file = by_name["link_to_file"]
        self.assertFalse(link_file.is_dir)
        self.assertTrue(link_file.is_link)
        self.assertEqual(link_file.size, 0)
        self.assertEqual(link_file.mtime, 195.0)

    def test_list_dir_root_paths(self) -> None:
        fake = FakeSFTP()
        fake.add_dir("/opt")
        ssh = self._ssh()
        with mock.patch.object(ssh, "_get_sftp", return_value=fake), _connected_patch():
            entries = ssh.list_dir("/")
        by_name = {e.name: e for e in entries}
        self.assertEqual(by_name["opt"].path, "/opt")
        self.assertEqual(by_name["home"].path, "/home")

    def test_list_dir_missing_raises(self) -> None:
        fake = FakeSFTP()
        ssh = self._ssh()
        with mock.patch.object(ssh, "_get_sftp", return_value=fake), _connected_patch():
            with self.assertRaises(DeckSSHError) as ctx:
                ssh.list_dir("/home/deck/missing")
        self.assertIs(type(ctx.exception), DeckSSHError)
        self.assertIn("прочитать каталог", str(ctx.exception))

    # -- mkdir -------------------------------------------------------------

    def test_mkdir_parents(self) -> None:
        fake = FakeSFTP()
        ssh = self._ssh()
        with mock.patch.object(ssh, "_get_sftp", return_value=fake), _connected_patch():
            ssh.mkdir("/home/deck/a/b/c")
            self.assertIn("/home/deck/a/b/c", fake.children)
            self.assertTrue(stat.S_ISDIR(fake.entries["/home/deck/a/b/c"].st_mode))
            self.assertIn("c", [c.filename for c in fake.children["/home/deck/a/b"]])

            # Повторное создание и существующий каталог — без ошибок
            ssh.mkdir("/home/deck/a/b/c")
            ssh.mkdir("/home/deck/Documents")
            ssh.mkdir("/home/deck")

            # Файл на месте каталога
            fake.add_file("/home/deck/file.txt", b"1")
            with self.assertRaises(DeckSSHError):
                ssh.mkdir("/home/deck/file.txt")
            with self.assertRaises(DeckSSHError):
                ssh.mkdir("/home/deck/file.txt/sub")

    def test_mkdir_without_parents(self) -> None:
        fake = FakeSFTP()
        ssh = self._ssh()
        with mock.patch.object(ssh, "_get_sftp", return_value=fake), _connected_patch():
            with self.assertRaises(DeckSSHError) as ctx:
                ssh.mkdir("/home/deck/x/y", parents=False)
            self.assertIn("родительск", str(ctx.exception).lower())
            ssh.mkdir("/home/deck/newdir", parents=False)
            self.assertIn("/home/deck/newdir", fake.children)

    # -- delete ------------------------------------------------------------

    def test_delete_file_dir_and_errors(self) -> None:
        fake = FakeSFTP()
        fake.add_file("/home/deck/file.txt", b"data")
        fake.add_dir("/home/deck/empty")
        fake.add_dir("/home/deck/full")
        fake.add_file("/home/deck/full/inner.txt", b"x")
        fake.add_dir("/home/deck/My Dir")
        fake.add_link(
            "/home/deck/dir_link",
            _FakeAttr("Documents", stat.S_IFDIR | 0o755, 4096, 1.0),
        )
        ssh = self._ssh()
        with mock.patch.object(ssh, "_get_sftp", return_value=fake), _connected_patch():
            # Файл
            ssh.delete("/home/deck/file.txt")
            self.assertNotIn("/home/deck/file.txt", fake.entries)
            # Симлинк на каталог удаляется как ссылка (remove), а не rmdir
            ssh.delete("/home/deck/dir_link")
            self.assertNotIn("/home/deck/dir_link", fake.entries)
            self.assertNotIn("/home/deck/dir_link", fake.rmdir_calls)
            # Пустой каталог без recursive
            ssh.delete("/home/deck/empty")
            self.assertNotIn("/home/deck/empty", fake.children)
            # Непустой каталог без recursive — ошибка
            with self.assertRaises(DeckSSHError) as ctx:
                ssh.delete("/home/deck/full")
            self.assertIn("не пуст", str(ctx.exception))
            self.assertIn("/home/deck/full", fake.entries)
            # Несуществующий путь
            with self.assertRaises(DeckSSHError) as ctx:
                ssh.delete("/home/deck/missing")
            self.assertIn("не найден", str(ctx.exception).lower())
            # Корень удалять нельзя
            with self.assertRaises(DeckSSHError):
                ssh.delete("/", recursive=True)

    def test_delete_recursive_uses_quoted_rm_rf(self) -> None:
        fake = FakeSFTP()
        fake.add_dir("/home/deck/My Dir")
        fake.add_file("/home/deck/My Dir/inner file.txt", b"x")
        ssh = self._ssh()
        ok = CommandResult("", "", "", 0)
        with mock.patch.object(ssh, "_get_sftp", return_value=fake), mock.patch.object(
            ssh, "exec", return_value=ok
        ) as exec_mock, _connected_patch():
            ssh.delete("/home/deck/My Dir", recursive=True)
            self.assertEqual(len(exec_mock.call_args_list), 1)
            self.assertEqual(
                exec_mock.call_args_list[0].args[0], "rm -rf -- '/home/deck/My Dir'"
            )
            exec_mock.reset_mock()
            ssh.delete("/home/deck/My Dir", recursive=True)
            self.assertEqual(exec_mock.call_args_list[0].args[0], "rm -rf -- '/home/deck/My Dir'")

    def test_delete_recursive_failure_raises(self) -> None:
        fake = FakeSFTP()
        fake.add_dir("/home/deck/full")
        fake.add_file("/home/deck/full/inner.txt", b"x")
        ssh = self._ssh()
        failed = CommandResult("", "", "rm: cannot remove: Permission denied", 1)
        with mock.patch.object(ssh, "_get_sftp", return_value=fake), mock.patch.object(
            ssh, "exec", return_value=failed
        ), _connected_patch():
            with self.assertRaises(DeckSSHError) as ctx:
                ssh.delete("/home/deck/full", recursive=True)
        self.assertIn("Permission denied", str(ctx.exception))

    # -- rename ------------------------------------------------------------

    def test_rename(self) -> None:
        fake = FakeSFTP()
        ssh = self._ssh()
        with mock.patch.object(ssh, "_get_sftp", return_value=fake), _connected_patch():
            fake.add_file("/home/deck/readme.txt", b"hello")
            ssh.rename("/home/deck/readme.txt", "/home/deck/docs.txt")
            self.assertIn("/home/deck/docs.txt", fake.entries)
            self.assertNotIn("/home/deck/readme.txt", fake.entries)
            self.assertEqual(fake.rename_calls, [("/home/deck/readme.txt", "/home/deck/docs.txt")])
            with self.assertRaises(DeckSSHError):
                ssh.rename("/home/deck/missing", "/home/deck/x")


class TestDeckSSHTransfers(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = self._tmp.name
        self.ssh = DeckSSH("steamdeck.local")
        self.fake = FakeSFTP()

    def _local_file(self, name: str, data: bytes) -> str:
        path = os.path.join(self.tmp, name)
        with open(path, "wb") as fh:
            fh.write(data)
        return path

    # -- upload ------------------------------------------------------------

    def test_upload_fresh_creates_parents_and_streams_chunks(self) -> None:
        data = _make_data(1_300_000)
        local = self._local_file("game.bin", data)
        calls: list[tuple[int, int | None, float]] = []
        remote = "/home/deck/uploads/deep/game.bin"
        with mock.patch.object(self.ssh, "_get_sftp", return_value=self.fake), _connected_patch():
            self.ssh.upload_file(local, remote, progress=lambda *a: calls.append(a))

        self.assertEqual(self.fake.files_data[remote], data)
        self.assertEqual(self.fake.entries[remote].st_size, len(data))
        self.assertIn("/home/deck/uploads/deep", self.fake.children)

        handle = self.fake.open_handles[-1]
        self.assertTrue(handle.closed)
        self.assertEqual(handle.write_calls, 3)  # 1.3 МБ / 512 КиБ = 3 чанка
        # Прогресс: первый вызов, возможно промежуточный, и обязательно финальный
        self.assertTrue(calls)
        self.assertEqual(calls[0][0], 0)
        self.assertEqual(calls[0][1], len(data))
        self.assertEqual(calls[-1][0], len(data))
        self.assertEqual(calls[-1][1], len(data))
        self.assertGreaterEqual(calls[-1][2], 0.0)
        self.assertLessEqual(len(calls), 3)

    def test_upload_resume_from_existing_size(self) -> None:
        data = _make_data(1_300_000)
        offset = 600_000
        remote = "/home/deck/game.bin"
        self.fake.add_file(remote, data[:offset])
        local = self._local_file("game.bin", data)
        calls: list[tuple[int, int | None, float]] = []
        with mock.patch.object(self.ssh, "_get_sftp", return_value=self.fake), _connected_patch():
            self.ssh.upload_file(local, remote, progress=lambda *a: calls.append(a))

        self.assertEqual(self.fake.files_data[remote], data)
        handle = self.fake.open_handles[-1]
        self.assertIn("r+", handle.mode)
        self.assertEqual(handle.write_calls, 2)  # (1_300_000 - 600_000) / 512 КиБ = 2
        self.assertEqual(calls[0][0], offset)
        self.assertEqual(calls[-1][0], len(data))

    def test_upload_equal_size_skips_transfer(self) -> None:
        data = _make_data(200_000)
        remote = "/home/deck/game.bin"
        self.fake.add_file(remote, data)
        local = self._local_file("game.bin", data)
        calls: list[tuple[int, int | None, float]] = []
        with mock.patch.object(self.ssh, "_get_sftp", return_value=self.fake), _connected_patch():
            self.ssh.upload_file(local, remote, progress=lambda *a: calls.append(a))

        self.assertEqual(calls, [(len(data), len(data), 0.0)])
        self.assertEqual(self.fake.open_handles, [])

    def test_upload_remote_larger_overwrites_from_scratch(self) -> None:
        data = _make_data(300_000)
        remote = "/home/deck/game.bin"
        self.fake.add_file(remote, data + b"extra-old-tail" * 1000)
        local = self._local_file("game.bin", data)
        calls: list[tuple[int, int | None, float]] = []
        with mock.patch.object(self.ssh, "_get_sftp", return_value=self.fake), _connected_patch():
            self.ssh.upload_file(local, remote, progress=lambda *a: calls.append(a))

        self.assertEqual(self.fake.files_data[remote], data)
        handle = self.fake.open_handles[-1]
        self.assertEqual(handle.mode, "wb")
        self.assertEqual(calls[0][0], 0)

    def test_upload_resume_false_always_overwrites(self) -> None:
        data = _make_data(1_300_000)
        remote = "/home/deck/game.bin"
        self.fake.add_file(remote, data[:600_000])
        local = self._local_file("game.bin", data)
        calls: list[tuple[int, int | None, float]] = []
        with mock.patch.object(self.ssh, "_get_sftp", return_value=self.fake), _connected_patch():
            self.ssh.upload_file(
                local, remote, progress=lambda *a: calls.append(a), resume=False
            )

        self.assertEqual(self.fake.files_data[remote], data)
        handle = self.fake.open_handles[-1]
        self.assertEqual(handle.mode, "wb")
        self.assertEqual(handle.write_calls, 3)
        self.assertEqual(calls[0][0], 0)

    def test_upload_cancel_before_start(self) -> None:
        data = _make_data(1_300_000)
        local = self._local_file("game.bin", data)
        remote = "/home/deck/game.bin"
        event = threading.Event()
        event.set()
        calls: list[tuple[int, int | None, float]] = []
        with mock.patch.object(self.ssh, "_get_sftp", return_value=self.fake), _connected_patch():
            with self.assertRaises(TransferCancelled):
                self.ssh.upload_file(
                    local, remote, progress=lambda *a: calls.append(a), cancel_event=event
                )
        # Файлы закрыты, данных не записано
        handle = self.fake.open_handles[-1]
        self.assertTrue(handle.closed)
        self.assertEqual(handle.write_calls, 0)
        self.assertEqual(self.fake.files_data[remote], b"")

    def test_upload_cancel_mid_transfer_keeps_partial_data(self) -> None:
        data = _make_data(1_300_000)
        local = self._local_file("game.bin", data)
        remote = "/home/deck/game.bin"
        cancel = _CancelOnNthCheck(2)  # первая проверка перед 1-м чанком, вторая — перед 2-м
        with mock.patch.object(self.ssh, "_get_sftp", return_value=self.fake), _connected_patch():
            with self.assertRaises(TransferCancelled):
                self.ssh.upload_file(local, remote, cancel_event=cancel)  # type: ignore[arg-type]
        chunk_size = ssh_client_module.TRANSFER_CHUNK_SIZE
        handle = self.fake.open_handles[-1]
        self.assertTrue(handle.closed)
        self.assertEqual(handle.write_calls, 1)
        self.assertEqual(self.fake.files_data[remote], data[:chunk_size])
        self.assertEqual(cancel.checks, 2)

    def test_upload_to_directory_path_appends_basename(self) -> None:
        data = _make_data(1000)
        local = self._local_file("report.txt", data)
        with mock.patch.object(self.ssh, "_get_sftp", return_value=self.fake), _connected_patch():
            self.ssh.upload_file(local, "/home/deck/Documents/")
            self.assertEqual(self.fake.files_data["/home/deck/Documents/report.txt"], data)
            self.ssh.upload_file(local, "/home/deck/Pictures")
            self.assertEqual(self.fake.files_data["/home/deck/Pictures/report.txt"], data)

    def test_upload_zero_byte_file(self) -> None:
        local = self._local_file("empty.txt", b"")
        calls: list[tuple[int, int | None, float]] = []
        with mock.patch.object(self.ssh, "_get_sftp", return_value=self.fake), _connected_patch():
            self.ssh.upload_file(local, "/home/deck/empty.txt", progress=lambda *a: calls.append(a))
        self.assertEqual(self.fake.files_data["/home/deck/empty.txt"], b"")
        self.assertEqual(calls[-1][0], 0)
        self.assertEqual(calls[-1][1], 0)

    # -- download ----------------------------------------------------------

    def test_download_fresh_creates_local_dirs(self) -> None:
        data = _make_data(1_300_000)
        remote = "/home/deck/Pictures/shot.png"
        self.fake.add_file(remote, data, mtime=1700000123.0)
        local = os.path.join(self.tmp, "new", "nested", "shot.png")
        calls: list[tuple[int, int | None, float]] = []
        with mock.patch.object(self.ssh, "_get_sftp", return_value=self.fake), _connected_patch():
            self.ssh.download_file(remote, local, progress=lambda *a: calls.append(a))

        with open(local, "rb") as fh:
            self.assertEqual(fh.read(), data)
        handle = self.fake.open_handles[-1]
        self.assertTrue(handle.closed)
        self.assertEqual(handle.read_calls, 4)  # 3 чанка с данными + чтение EOF
        self.assertEqual(calls[0][0], 0)
        self.assertEqual(calls[0][1], len(data))
        self.assertEqual(calls[-1][0], len(data))
        self.assertEqual(calls[-1][1], len(data))
        self.assertLessEqual(len(calls), 3)
        self.assertAlmostEqual(os.path.getmtime(local), 1700000123.0, places=0)

    def test_download_resume_from_local_size(self) -> None:
        data = _make_data(1_300_000)
        offset = 600_000
        remote = "/home/deck/big.bin"
        self.fake.add_file(remote, data)
        local = self._local_file("big.bin", data[:offset])
        calls: list[tuple[int, int | None, float]] = []
        with mock.patch.object(self.ssh, "_get_sftp", return_value=self.fake), _connected_patch():
            self.ssh.download_file(remote, local, progress=lambda *a: calls.append(a))

        with open(local, "rb") as fh:
            self.assertEqual(fh.read(), data)
        handle = self.fake.open_handles[-1]
        self.assertEqual(handle.mode, "rb")
        self.assertEqual(calls[0][0], offset)
        self.assertEqual(calls[-1][0], len(data))
        # Первое чтение началось с offset
        self.assertEqual(handle.read_calls, 2 + 1)  # 2 чанка + EOF

    def test_download_equal_size_skips_transfer(self) -> None:
        data = _make_data(200_000)
        remote = "/home/deck/big.bin"
        self.fake.add_file(remote, data)
        local = self._local_file("big.bin", data)
        calls: list[tuple[int, int | None, float]] = []
        with mock.patch.object(self.ssh, "_get_sftp", return_value=self.fake), _connected_patch():
            self.ssh.download_file(remote, local, progress=lambda *a: calls.append(a))

        self.assertEqual(calls, [(len(data), len(data), 0.0)])
        self.assertEqual(self.fake.open_handles, [])

    def test_download_local_larger_overwrites(self) -> None:
        data = _make_data(300_000)
        remote = "/home/deck/big.bin"
        self.fake.add_file(remote, data)
        local = self._local_file("big.bin", data + b"stale-tail" * 1000)
        calls: list[tuple[int, int | None, float]] = []
        with mock.patch.object(self.ssh, "_get_sftp", return_value=self.fake), _connected_patch():
            self.ssh.download_file(remote, local, progress=lambda *a: calls.append(a))

        with open(local, "rb") as fh:
            self.assertEqual(fh.read(), data)
        self.assertEqual(calls[0][0], 0)

    def test_download_resume_false_overwrites(self) -> None:
        data = _make_data(1_300_000)
        remote = "/home/deck/big.bin"
        self.fake.add_file(remote, data)
        local = self._local_file("big.bin", data[:600_000])
        with mock.patch.object(self.ssh, "_get_sftp", return_value=self.fake), _connected_patch():
            self.ssh.download_file(remote, local, resume=False)
        with open(local, "rb") as fh:
            self.assertEqual(fh.read(), data)

    def test_download_cancel_closes_files(self) -> None:
        data = _make_data(1_300_000)
        remote = "/home/deck/big.bin"
        self.fake.add_file(remote, data)
        local = os.path.join(self.tmp, "big.bin")
        cancel = _CancelOnNthCheck(2)
        with mock.patch.object(self.ssh, "_get_sftp", return_value=self.fake), _connected_patch():
            with self.assertRaises(TransferCancelled):
                self.ssh.download_file(remote, local, cancel_event=cancel)  # type: ignore[arg-type]
        handle = self.fake.open_handles[-1]
        self.assertTrue(handle.closed)
        chunk_size = ssh_client_module.TRANSFER_CHUNK_SIZE
        with open(local, "rb") as fh:
            self.assertEqual(fh.read(), data[:chunk_size])
        self.assertEqual(cancel.checks, 2)

    def test_download_errors(self) -> None:
        with mock.patch.object(self.ssh, "_get_sftp", return_value=self.fake), _connected_patch():
            with self.assertRaises(DeckSSHError) as ctx:
                self.ssh.download_file("/home/deck/nope.bin", os.path.join(self.tmp, "x.bin"))
            self.assertIn("не найден", str(ctx.exception).lower())
            with self.assertRaises(DeckSSHError) as ctx:
                self.ssh.download_file("/home/deck/Documents", os.path.join(self.tmp, "y.bin"))
            self.assertIn("каталогом", str(ctx.exception).lower())

    def test_download_to_directory_path_appends_basename(self) -> None:
        data = b"abc123"
        self.fake.add_file("/home/deck/docs/file.txt", data)
        target_dir = os.path.join(self.tmp, "dest")
        os.makedirs(target_dir)
        with mock.patch.object(self.ssh, "_get_sftp", return_value=self.fake), _connected_patch():
            self.ssh.download_file("/home/deck/docs/file.txt", target_dir)
            with open(os.path.join(target_dir, "file.txt"), "rb") as fh:
                self.assertEqual(fh.read(), data)
            self.ssh.download_file("/home/deck/docs/file.txt", target_dir + os.sep)
            self.assertTrue(os.path.isfile(os.path.join(target_dir, "file.txt")))


# ===========================================================================
# 7. DeckOps: чистые функции и команды
# ===========================================================================

STATUS_SAMPLE = "\n".join(
    [
        "@@HOSTNAME@@steamdeck",
        "@@OS@@SteamOS 3.5.7",
        "@@KERNEL@@6.1.0-valve36-1-neptune-rc1",
        "@@UPTIME@@93784.55",
        "@@USER@@deck",
        "@@IP@@192.168.1.42 10.0.0.5",
        "@@BATTERY@@87|Charging",
        "@@AC@@1",
        "@@MODE@@desktop",
        "@@DISK@@/dev/nvme0n1p5 10000000 2000000 8000000 20% /home",
    ]
)

FIND_SAMPLE = (
    "1700000100.5\t2048\t/home/deck/Pictures/Screenshots/old.png\n"
    "1700000500.25\t4096\t/home/deck/.local/share/Steam/userdata/123/760/remote/440/screenshots/new.jpg\n"
    "1700000300.0\t1024\t/home/deck/Pictures/Screenshots/mid.JPEG\n"
    "1700000400.0\t999\t/home/deck/Pictures/Screenshots/notes.txt\n"
    "1700000400.0\t100\t/home/deck/Pictures/Screenshots/mid.JPEG\n"
    "garbage line\n"
    "1700000600.0\t10\trelative/path.png\n"
)


class TestDeckOpsFormatting(unittest.TestCase):
    def test_format_uptime(self) -> None:
        self.assertEqual(format_uptime(0), "0 с")
        self.assertEqual(format_uptime(-5), "0 с")
        self.assertEqual(format_uptime(45), "45 с")
        self.assertEqual(format_uptime(60), "1 мин")
        self.assertEqual(format_uptime(3660), "1 ч 01 мин")
        self.assertEqual(format_uptime(90000), "1 д 1 ч 0 мин")
        self.assertEqual(format_uptime(93784.55), "1 д 2 ч 3 мин")
        self.assertEqual(format_uptime("bad"), "0 с")  # type: ignore[arg-type]

    def test_uptime_float_hybrid(self) -> None:
        uptime = Uptime(3661.0)
        self.assertIsInstance(uptime, float)
        self.assertEqual(uptime, 3661.0)
        self.assertEqual(str(uptime), "1 ч 01 мин")
        self.assertEqual(f"{uptime}", "1 ч 01 мин")
        self.assertEqual(f"{uptime:.0f}", "3661")
        self.assertEqual(f"{uptime:.1f}", "3661.0")
        self.assertEqual(uptime + 1, 3662.0)
        self.assertIn("3661.0", json.dumps({"u": uptime}))
        self.assertEqual(repr(uptime), "Uptime(3661.0)")

    def test_pick_ipv4(self) -> None:
        self.assertEqual(pick_ipv4(""), "")
        self.assertEqual(pick_ipv4("127.0.0.1"), "")
        self.assertEqual(pick_ipv4("127.0.0.1 192.168.1.50 10.0.0.1"), "192.168.1.50")
        self.assertEqual(pick_ipv4("fe80::1 10.1.2.3/24"), "10.1.2.3")
        self.assertEqual(pick_ipv4("::1 192.168.0.7\n"), "192.168.0.7")
        self.assertEqual(pick_ipv4("not-an-ip 999.1.1.1 10.0.0.256"), "")
        self.assertEqual(pick_ipv4("10.0.0.2"), "10.0.0.2")

    def test_parse_status_full(self) -> None:
        status = parse_status_output(STATUS_SAMPLE)
        self.assertEqual(status["hostname"], "steamdeck")
        self.assertEqual(status["os"], "SteamOS 3.5.7")
        self.assertEqual(status["kernel"], "6.1.0-valve36-1-neptune-rc1")
        self.assertEqual(status["uptime"], 93784.55)
        self.assertIsInstance(status["uptime"], Uptime)
        self.assertEqual(str(status["uptime"]), "1 д 2 ч 3 мин")
        self.assertEqual(status["ip"], "192.168.1.42")
        self.assertEqual(status["battery_percent"], 87)
        self.assertEqual(status["battery_status"], "Charging")
        self.assertIs(status["ac_online"], True)
        self.assertEqual(status["disk_total_gb"], round(10000000 / 1048576, 2))
        self.assertEqual(status["disk_free_gb"], round(8000000 / 1048576, 2))
        self.assertEqual(status["session_mode"], "desktop")
        self.assertEqual(status["user"], "deck")
        self.assertEqual(
            set(status.keys()),
            {
                "hostname",
                "os",
                "kernel",
                "uptime",
                "ip",
                "battery_percent",
                "battery_status",
                "ac_online",
                "disk_free_gb",
                "disk_total_gb",
                "session_mode",
                "user",
            },
        )

    def test_parse_status_empty_and_garbage(self) -> None:
        for text in ("", "garbage\n@@\n@@NOVALUE\n@@@key@@value"):
            with self.subTest(text=text):
                status = parse_status_output(text)
                expected = empty_status()
                self.assertEqual(set(status.keys()), set(expected.keys()))
                for key, value in expected.items():
                    self.assertEqual(status[key], value, key)
                self.assertEqual(status["session_mode"], "unknown")
                self.assertEqual(status["uptime"], 0.0)
                self.assertIsNone(status["battery_percent"])
                self.assertIsNone(status["ac_online"])

    def test_parse_status_partial_and_quirks(self) -> None:
        text = "\r\n".join(
            [
                "@@HOSTNAME@@deck",
                "@@UPTIME@@not-a-number",
                "@@IP@@127.0.0.1 10.2.3.4/24",
                "@@BATTERY@@42|Discharging",
                "@@AC@@0",
                "@@MODE@@gaming",
                "@@DISK@@garbage here",
            ]
        )
        status = parse_status_output(text)
        self.assertEqual(status["hostname"], "deck")
        self.assertEqual(status["os"], "")
        self.assertEqual(status["kernel"], "")
        self.assertEqual(status["uptime"], 0.0)
        self.assertEqual(status["ip"], "10.2.3.4")
        self.assertEqual(status["battery_percent"], 42)
        self.assertEqual(status["battery_status"], "Discharging")
        self.assertIs(status["ac_online"], False)
        self.assertIsNone(status["disk_free_gb"])
        self.assertIsNone(status["disk_total_gb"])
        self.assertEqual(status["session_mode"], "gaming")
        self.assertEqual(status["user"], "")

        weird = parse_status_output(
            "@@BATTERY@@abc|\n@@AC@@maybe\n@@MODE@@weird\n@@DISK@@/dev/x 100 10 90 10% /home\n"
        )
        self.assertIsNone(weird["battery_percent"])
        self.assertIsNone(weird["battery_status"])
        self.assertIsNone(weird["ac_online"])
        self.assertEqual(weird["session_mode"], "unknown")
        self.assertEqual(weird["disk_total_gb"], round(100 / 1048576, 2))
        self.assertEqual(weird["disk_free_gb"], round(90 / 1048576, 2))

    def test_build_status_command_has_sections(self) -> None:
        command = build_status_command()
        for marker in (
            "@@HOSTNAME@@",
            "@@OS@@",
            "@@KERNEL@@",
            "@@UPTIME@@",
            "@@USER@@",
            "@@IP@@",
            "@@BATTERY@@",
            "@@AC@@",
            "@@MODE@@",
            "@@DISK@@",
        ):
            self.assertIn(marker, command)
        for needle in (
            "uname -n",
            "/proc/sys/kernel/hostname",
            "/etc/os-release",
            "PRETTY_NAME",
            "uname -r",
            "/proc/uptime",
            "hostname -I",
            "ip -4",
            "/sys/class/power_supply/BAT",
            "capacity",
            "status",
            "/online",
            "/proc/[0-9]*/comm",
            "/proc/[0-9]*/cmdline",
            "df -Pk /home",
        ):
            self.assertIn(needle, command)
        # Утилиты, которых может не быть на SteamOS, не используются
        self.assertNotIn("$(hostname 2>/dev/null)", command)
        self.assertNotIn("pgrep", command)
        self.assertNotIn("@@MODE_DETECTION@@", command)

    def test_build_status_command_hostname_without_hostname_binary(self) -> None:
        """На SteamOS нет команды hostname: имя берётся из uname -n / /proc."""
        command = build_status_command()
        self.assertIn('HOST="$(uname -n 2>/dev/null)"', command)
        self.assertIn(
            '[ -n "$HOST" ] || HOST="$(cat /proc/sys/kernel/hostname 2>/dev/null)"',
            command,
        )
        self.assertIn("printf '@@HOSTNAME@@%s\\n' \"$HOST\"", command)
        # Имя хоста больше не запрашивается через команду hostname
        self.assertNotIn("$(hostname 2>/dev/null)", command)
        self.assertNotIn("$(hostname)", command)
        # IP сначала определяется через iproute2 (ip есть на SteamOS), hostname -I — лишь запасной вариант
        self.assertLess(command.index("ip -4 -o addr show scope global"), command.index("hostname -I"))

        # Вывод скрипта на Deck, где hostname отсутствует, а uname -n вернул steamdeck
        output = "\n".join(
            [
                "@@HOSTNAME@@steamdeck",
                "@@OS@@SteamOS 3.7.0",
                "@@KERNEL@@6.11.11-valve1-1-neptune-2",
                "@@UPTIME@@12345.67",
                "@@USER@@deck",
                "@@IP@@192.168.1.50",
                "@@BATTERY@@100|Full",
                "@@AC@@1",
                "@@MODE@@desktop",
                "@@DISK@@/dev/nvme0n1p5 10000000 2000000 8000000 20% /home",
            ]
        )
        status = parse_status_output(output)
        self.assertEqual(status["hostname"], "steamdeck")
        self.assertEqual(status["session_mode"], "desktop")
        self.assertEqual(status["os"], "SteamOS 3.7.0")
        self.assertEqual(status["ip"], "192.168.1.50")
        self.assertEqual(status["user"], "deck")

        # Если ни uname -n, ни /proc/sys/kernel/hostname ничего не дали — пустая строка
        status_empty = parse_status_output("@@HOSTNAME@@\n@@MODE@@gaming\n")
        self.assertEqual(status_empty["hostname"], "")
        self.assertEqual(status_empty["session_mode"], "gaming")

    def test_status_mode_detection_uses_masked_patterns(self) -> None:
        """Шаблоны режима замаскированы и не содержат имён процессов в открытом виде.

        Иначе запасной поиск по /proc/*/cmdline находил бы собственную
        команду SSH-сессии (в её тексте есть эти имена) и всегда давал бы desktop.
        """
        command = build_status_command()
        for prefix in DESKTOP_PROCESS_PREFIXES + GAMING_PROCESS_PREFIXES:
            self.assertNotIn(prefix, command, f"открытое имя «{prefix}» в тексте скрипта")
            masked = f"[{prefix[0]}]{prefix[1:]}"
            self.assertIn(f"{masked}*", command)
            self.assertIn(f"*{masked}*", command)
        self.assertIn("MODE=desktop", command)
        self.assertIn("MODE=gaming", command)
        self.assertIn("MODE=unknown", command)
        self.assertIn("printf '@@MODE@@%s\\n' \"$MODE\"", command)

    def test_detect_session_mode_rules(self) -> None:
        cases = [
            ([], "unknown"),
            (["bash", "sh", "systemd", "steam", "sshd"], "unknown"),
            (["kwin_wayland"], "desktop"),
            (["bash", "kwin_wayland", "plasmashell", "startplasma-way"], "desktop"),
            (["kwin_wayland_wr"], "desktop"),          # comm обрезан до 15 символов
            (["startplasma-way"], "desktop"),          # comm обрезан до 15 символов
            (["plasmashell"], "desktop"),
            (["gamescope"], "gaming"),
            (["bash", "gamescope", "steam", "steamwebhelper"], "gaming"),
            (["gamescope", "kwin_wayland"], "desktop"),  # desktop имеет приоритет
            (["gamescope", "plasmashell"], "desktop"),
            (["  kwin_wayland  ", ""], "desktop"),
            (["Gamescope", "KWIN_WAYLAND"], "unknown"),  # имена регистрозависимы
        ]
        for names, expected in cases:
            with self.subTest(names=names):
                self.assertEqual(detect_session_mode(names), expected)

    # -- быстрые пути ------------------------------------------------------

    def test_compose_quick_paths(self) -> None:
        home = "/home/deck"
        base = compose_quick_paths(home, lambda _p: False)
        self.assertEqual(
            list(base.keys()),
            ["Домашняя", "Загрузки", "Рабочий стол", "Steam", "Скриншоты Deck"],
        )
        self.assertEqual(base["Домашняя"], "/home/deck")
        self.assertEqual(base["Загрузки"], "/home/deck/Downloads")
        self.assertEqual(base["Рабочий стол"], "/home/deck/Desktop")
        self.assertEqual(base["Steam"], "/home/deck/.local/share/Steam")
        self.assertEqual(base["Скриншоты Deck"], "/home/deck/Pictures/Screenshots")

        # Нормализация home с завершающим слэшем
        self.assertEqual(compose_quick_paths("/home/deck/", lambda _p: False), base)

        shots_steam = "/home/deck/Pictures/Screenshots"
        shots_pictures = "/home/deck/Pictures"
        hogwarts = "/home/deck/.local/share/Steam/steamapps/common/Hogwarts Legacy"

        only_pictures = compose_quick_paths(home, lambda p: p == shots_pictures)
        self.assertEqual(only_pictures["Скриншоты Deck"], shots_pictures)
        self.assertNotIn("Hogwarts Legacy", only_pictures)

        both = compose_quick_paths(home, lambda p: p in (shots_steam, shots_pictures, hogwarts))
        self.assertEqual(both["Скриншоты Deck"], shots_steam)
        self.assertEqual(both["Hogwarts Legacy"], hogwarts)
        self.assertEqual(
            list(both.keys()),
            ["Домашняя", "Загрузки", "Рабочий стол", "Steam", "Hogwarts Legacy", "Скриншоты Deck"],
        )

    def test_build_check_dirs_command_quotes_paths(self) -> None:
        command = build_check_dirs_command(
            ["/home/deck/.local/share/Steam/steamapps/common/Hogwarts Legacy", "/home/deck/Pictures"]
        )
        self.assertIn(shlex.quote("/home/deck/.local/share/Steam/steamapps/common/Hogwarts Legacy"), command)
        self.assertIn("'/home/deck/.local/share/Steam/steamapps/common/Hogwarts Legacy'", command)
        self.assertIn("[ -d \"$p\" ]", command)
        self.assertEqual(build_check_dirs_command([]), "true")

    # -- скриншоты ---------------------------------------------------------

    def test_parse_screenshot_find_output(self) -> None:
        entries = parse_screenshot_find_output(FIND_SAMPLE)
        self.assertEqual(
            [e.path for e in entries],
            [
                "/home/deck/.local/share/Steam/userdata/123/760/remote/440/screenshots/new.jpg",
                "/home/deck/Pictures/Screenshots/mid.JPEG",
                "/home/deck/Pictures/Screenshots/old.png",
            ],
        )
        newest = entries[0]
        self.assertEqual(newest.name, "new.jpg")
        self.assertEqual(newest.size, 4096)
        self.assertEqual(newest.mtime, 1700000500.25)
        self.assertFalse(newest.is_dir)
        self.assertFalse(newest.is_link)
        self.assertEqual(newest.mode, 0)
        self.assertEqual(entries[1].name, "mid.JPEG")
        self.assertEqual(entries[1].size, 1024)
        self.assertEqual(entries[2].mtime, 1700000100.5)
        self.assertEqual(parse_screenshot_find_output(""), [])

    def test_build_find_screenshots_command(self) -> None:
        command = build_find_screenshots_command()
        for needle in (
            '"$HOME/.local/share/Steam/userdata"',
            "*/760/remote/*/screenshots/*",
            '"$HOME/Pictures/Screenshots"',
            "-iname '*.png'",
            "-iname '*.jpg'",
            "-iname '*.jpeg'",
            "-printf '%T@\\t%s\\t%p\\n'",
            "-type f",
        ):
            self.assertIn(needle, command)

    def test_default_screenshot_path(self) -> None:
        moment = datetime.datetime(2024, 1, 2, 3, 4, 5)
        self.assertEqual(
            default_screenshot_path("/home/deck", moment),
            "/home/deck/Pictures/SteamDeckManager/screenshot_20240102_030405.png",
        )
        self.assertEqual(
            default_screenshot_path("/home/deck/", moment),
            "/home/deck/Pictures/SteamDeckManager/screenshot_20240102_030405.png",
        )

    def test_build_screenshot_command(self) -> None:
        path = "/home/deck/Pictures/Steam Deck/shot 1.png"
        command = build_screenshot_command(path)
        self.assertTrue(command.startswith(REMOTE_ENV_PREFIX))
        for needle in (
            "export DISPLAY=:0",
            "/run/user/1000/xauth_*",
            "XAUTHORITY",
            "mkdir -p '/home/deck/Pictures/Steam Deck'",
            "spectacle -b -n -f -o '/home/deck/Pictures/Steam Deck/shot 1.png'",
            "[ ! -s",
        ):
            self.assertIn(needle, command)

    # -- режим «не засыпать» -----------------------------------------------

    def test_awake_commands_exact(self) -> None:
        self.assertEqual(
            REMOTE_ENV_PREFIX,
            "export XDG_RUNTIME_DIR=/run/user/1000 "
            "DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/1000/bus; ",
        )
        set_cmd = build_set_awake_command()
        self.assertTrue(set_cmd.startswith(REMOTE_ENV_PREFIX))
        self.assertIn(
            "systemd-run --user --unit=steamdeck-manager-inhibit systemd-inhibit "
            "--what=idle:sleep --who=steamdeck-manager "
            '--why="Steam Deck Manager keep awake" --mode=block sleep 28800',
            set_cmd,
        )
        self.assertEqual(
            build_stop_awake_command(),
            REMOTE_ENV_PREFIX + "systemctl --user stop steamdeck-manager-inhibit.service",
        )
        self.assertTrue(build_is_awake_command().startswith(REMOTE_ENV_PREFIX))
        self.assertIn(
            "systemctl --user is-active steamdeck-manager-inhibit.service",
            build_is_awake_command(),
        )
        self.assertEqual(AWAKE_SERVICE, "steamdeck-manager-inhibit.service")


# ===========================================================================
# 8. DeckOps: методы через FakeSSH
# ===========================================================================

class TestDeckOpsWithFakeSSH(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = self._tmp.name

    def _ops(self, fake: FakeSSH) -> DeckOps:
        return DeckOps(fake)  # type: ignore[arg-type]

    def test_get_status(self) -> None:
        fake = FakeSSH()
        fake.responses = [CommandResult("", STATUS_SAMPLE, "", 0)]
        status = self._ops(fake).get_status()
        self.assertEqual(status, parse_status_output(STATUS_SAMPLE))
        self.assertEqual(fake.commands, [build_status_command()])

    def test_get_quick_paths(self) -> None:
        fake = FakeSSH(home="/home/deck")
        fake.responses = [
            CommandResult("", "/home/deck/Pictures\n", "", 0),
        ]
        paths = self._ops(fake).get_quick_paths()
        self.assertEqual(paths["Скриншоты Deck"], "/home/deck/Pictures")
        self.assertNotIn("Hogwarts Legacy", paths)
        self.assertEqual(len(fake.commands), 1)

        fake = FakeSSH(home="/home/deck")
        fake.responses = [
            CommandResult(
                "",
                "/home/deck/.local/share/Steam/steamapps/common/Hogwarts Legacy\n"
                "/home/deck/Pictures/Screenshots\n",
                "",
                0,
            )
        ]
        paths = self._ops(fake).get_quick_paths()
        self.assertEqual(
            paths["Hogwarts Legacy"],
            "/home/deck/.local/share/Steam/steamapps/common/Hogwarts Legacy",
        )
        self.assertEqual(paths["Скриншоты Deck"], "/home/deck/Pictures/Screenshots")

    def test_get_quick_paths_survives_exec_error(self) -> None:
        fake = FakeSSH()
        fake.responses = [DeckSSHError("exec failed")]
        paths = self._ops(fake).get_quick_paths()
        self.assertEqual(paths["Домашняя"], "/home/deck")
        self.assertEqual(paths["Скриншоты Deck"], "/home/deck/Pictures/Screenshots")
        self.assertNotIn("Hogwarts Legacy", paths)

    def test_find_screenshots(self) -> None:
        fake = FakeSSH()
        fake.responses = [CommandResult("", FIND_SAMPLE, "", 0)]
        ops = self._ops(fake)
        shots = ops.find_screenshots()
        self.assertEqual(len(shots), 3)
        self.assertEqual(shots[0].name, "new.jpg")
        self.assertEqual(fake.commands, [build_find_screenshots_command()])

        fake = FakeSSH()
        fake.responses = [CommandResult("", FIND_SAMPLE, "", 0)]
        self.assertEqual(len(self._ops(fake).find_screenshots(limit=2)), 2)
        self.assertEqual(self._ops(fake).find_screenshots(limit=0), [])

    def test_find_screenshots_ignores_errors(self) -> None:
        fake = FakeSSH()
        fake.responses = [DeckSSHError("boom")]
        self.assertEqual(self._ops(fake).find_screenshots(), [])
        fake = FakeSSH()
        fake.responses = [CommandResult("", "", "find: not found", 127)]
        self.assertEqual(self._ops(fake).find_screenshots(), [])
        fake = FakeSSH()
        self.assertEqual(self._ops(fake).find_screenshots(limit=-1), [])
        self.assertEqual(fake.commands, [])

    def test_download_latest_screenshot(self) -> None:
        fake = FakeSSH()
        fake.responses = [CommandResult("", FIND_SAMPLE, "", 0)]
        ops = self._ops(fake)
        local_dir = os.path.join(self.tmp, "SteamDeckManager")
        result = ops.download_latest_screenshot(local_dir)
        expected_path = os.path.join(local_dir, "new.jpg")
        self.assertEqual(result, expected_path)
        self.assertTrue(os.path.isfile(expected_path))
        remote_newest = (
            "/home/deck/.local/share/Steam/userdata/123/760/remote/440/screenshots/new.jpg"
        )
        self.assertEqual(fake.downloads, [(remote_newest, expected_path, True)])

    def test_download_latest_screenshot_none_when_empty(self) -> None:
        fake = FakeSSH()
        fake.responses = [CommandResult("", "", "", 0)]
        result = self._ops(fake).download_latest_screenshot(os.path.join(self.tmp, "pics"))
        self.assertIsNone(result)
        self.assertEqual(fake.downloads, [])

    def test_take_screenshot_default_path(self) -> None:
        fake = FakeSSH(home="/home/deck")
        fake.responses = [CommandResult("", "", "", 0)]
        result = self._ops(fake).take_screenshot()
        self.assertRegex(
            result, r"^/home/deck/Pictures/SteamDeckManager/screenshot_\d{8}_\d{6}\.png$"
        )
        self.assertEqual(len(fake.commands), 1)
        command = fake.commands[0]
        self.assertTrue(command.startswith(REMOTE_ENV_PREFIX))
        self.assertIn("spectacle -b -n -f -o", command)
        self.assertIn("/usr/bin/gamescopectl screenshot", command)
        self.assertIn("gamescope-session.service", command)
        self.assertIn("pgrep -x gamescope-wl", command)
        self.assertIn("timeout 20 spectacle", command)
        self.assertIn(shlex.quote(result), command)
        self.assertIn("DISPLAY=:0", command)
        self.assertIn("XAUTHORITY", command)

    def test_take_screenshot_custom_path(self) -> None:
        fake = FakeSSH()
        fake.responses = [CommandResult("", "", "", 0)]
        result = self._ops(fake).take_screenshot("/home/deck/My Shots/custom.png")
        self.assertEqual(result, "/home/deck/My Shots/custom.png")
        self.assertIn("'/home/deck/My Shots/custom.png'", fake.commands[0])

    def test_take_screenshot_relative_path_resolved_from_home(self) -> None:
        fake = FakeSSH(home="/home/deck")
        fake.responses = [CommandResult("", "", "", 0)]
        result = self._ops(fake).take_screenshot("My Shots/shot 1.png")
        self.assertEqual(result, "/home/deck/My Shots/shot 1.png")
        self.assertIn("'/home/deck/My Shots/shot 1.png'", fake.commands[0])

    def test_take_screenshot_failure(self) -> None:
        fake = FakeSSH()
        fake.responses = [CommandResult("", "", "spectacle: command not found", 127)]
        with self.assertRaises(DeckSSHError) as ctx:
            self._ops(fake).take_screenshot("/home/deck/shot.png")
        self.assertIn("spectacle: command not found", str(ctx.exception))

    def test_set_awake_true(self) -> None:
        fake = FakeSSH()
        fake.responses = [CommandResult("", "", "", 0)]
        self._ops(fake).set_awake(True)
        self.assertEqual(fake.commands, [build_set_awake_command()])

        fake = FakeSSH()
        fake.responses = [CommandResult("", "", "Failed to start transient service unit", 1)]
        with self.assertRaises(DeckSSHError) as ctx:
            self._ops(fake).set_awake(True)
        self.assertIn("Failed to start", str(ctx.exception))

    def test_set_awake_false_ignores_errors(self) -> None:
        fake = FakeSSH()
        fake.responses = [CommandResult("", "", "Failed to stop unit", 5)]
        self._ops(fake).set_awake(False)
        self.assertEqual(fake.commands, [build_stop_awake_command()])

        fake = FakeSSH()
        fake.responses = [DeckSSHError("connection lost")]
        self._ops(fake).set_awake(False)  # не должно выбрасывать
        self.assertEqual(fake.commands, [build_stop_awake_command()])

    def test_is_awake_enabled(self) -> None:
        fake = FakeSSH()
        fake.responses = [
            CommandResult("", "active\n", "", 0),
            CommandResult("", "inactive\n", "", 3),
            CommandResult("", "failed\n", "", 3),
            CommandResult("", "", "", 1),
        ]
        ops = self._ops(fake)
        self.assertTrue(ops.is_awake_enabled())
        self.assertFalse(ops.is_awake_enabled())
        self.assertFalse(ops.is_awake_enabled())
        self.assertFalse(ops.is_awake_enabled())
        self.assertEqual(fake.commands, [build_is_awake_command()] * 4)


if __name__ == "__main__":
    unittest.main()
