"""Unit-тесты core.game_settings (SPEC_v13 §1.2): пресеты Unreal Engine,
поиск GameUserSettings.ini, проверка запущенной игры, правка INI как текста
(сохранение строк/порядка/CRLF), бэкап/восстановление, атомарная запись.
Без сети и реального Deck — только фейковые SSH/SFTP (FakeSFTP из test_core).
"""

from __future__ import annotations

import posixpath
import re
import unittest

from steamdeck_manager.core import CommandResult
from steamdeck_manager.core.game_settings import (
    GameSettingsError,
    GameSettingsFile,
    SettingsChange,
    SettingsPreset,
    _apply_preset_text,
    _apply_values_text,
    _expected_values,
    _values_expected,
    apply_ue_preset,
    apply_ue_values,
    backup_path_for,
    find_game_settings,
    game_process_running,
    normalize_ue_values,
    preview_ue_preset,
    preview_ue_values,
    read_game_settings,
    restore_ue_settings,
    ue_preset_state,
    ue_presets,
)
from steamdeck_manager.tests.test_core import FakeSFTP

SETTINGS_PATH = (
    "/home/deck/.local/share/Steam/steamapps/compatdata/990080/pfx/drive_c/users/"
    "steamuser/AppData/Local/Hogwarts Legacy/Saved/Config/WindowsNoEditor/"
    "GameUserSettings.ini"
)
BACKUP_PATH = SETTINGS_PATH + ".deckdeck.bak"
TMP_PATH = SETTINGS_PATH + ".deckdeck.tmp"

QUALITY_KEYS = (
    "sg.ViewDistanceQuality",
    "sg.AntiAliasingQuality",
    "sg.ShadowQuality",
    "sg.PostProcessQuality",
    "sg.TextureQuality",
    "sg.EffectsQuality",
    "sg.FoliageQuality",
    "sg.ShadingQuality",
    "sg.VolumetricsQuality",
    "sg.SkyQuality",
    "sg.PopulationQuality",
)
RAYTRACING_KEYS = (
    "sg.RaytracingQuality",
    "sg.RaytracingReflectionsQuality",
    "sg.RaytracingShadowsQuality",
)

# Реалистичный образец Hogwarts Legacy: пользовательский (custom) микс настроек.
ORIGINAL_LF = """[/Script/Engine.GameUserSettings]
bUseVSync=False
bUseDynamicResolution=False
ResolutionSizeX=1280
ResolutionSizeY=720
LastUserConfirmedResolutionSizeX=1280
LastUserConfirmedResolutionSizeY=720
WindowPosX=-1
WindowPosY=-1
FullscreenMode=1
LastConfirmedFullscreenMode=1
PreferredFullscreenMode=1
Version=5
AudioQualityLevel=0
LastConfirmedAudioQualityLevel=0
FrameRateLimit=120.000000
DesiredScreenWidth=1280
DesiredScreenHeight=800
LastUserConfirmedDesiredScreenWidth=1280
LastUserConfirmedDesiredScreenHeight=800
LastRecommendedScreenWidth=1280.000000
LastRecommendedScreenHeight=800.000000
LastCPUBenchmarkResult=-1.000000
LastGPUBenchmarkResult=-1.000000
LastCPUBenchmarkSteps=0.0
LastGPUBenchmarkSteps=0.0
LastGPUBenchmarkMultiplier=1.000000
bUseHDRDisplayOutput=False
HDRDisplayOutputNits=1000

[ScalabilityGroups]
sg.ResolutionQuality=66.000000
sg.ViewDistanceQuality=2
sg.AntiAliasingQuality=2
sg.ShadowQuality=1
sg.PostProcessQuality=2
sg.TextureQuality=2
sg.EffectsQuality=1
sg.FoliageQuality=1
sg.ShadingQuality=1
sg.VolumetricsQuality=1
sg.SkyQuality=2
sg.PopulationQuality=0
sg.RaytracingQuality=1
sg.RaytracingReflectionsQuality=0
sg.RaytracingShadowsQuality=0

[/Script/Engine.RendererSettings]
r.DefaultFeature.AntiAliasing=2
r.Shadow.MaxCSMResolution=2048
; player comment line
r.CustomLine=keep me

[Branding]
BrandingImage=None
"""


# ---------------------------------------------------------------------------
# Фейковый SSH/SFTP
# ---------------------------------------------------------------------------

class _GameSSH:
    """Фейковый DeckSSH для game_settings: exec (pgrep/find) + SFTP (FakeSFTP)."""

    def __init__(
        self,
        sftp=None,
        *,
        home: str = "/home/deck",
        running: bool = False,
        find_output: str = "",
        exec_error: Exception | None = None,
        home_error: Exception | None = None,
        find_exit: int = 0,
        find_stderr: str = "",
    ) -> None:
        self.sftp = sftp
        self.home = home
        self.running = running
        self.find_output = find_output
        self.exec_error = exec_error
        self.home_error = home_error
        self.find_exit = find_exit
        self.find_stderr = find_stderr
        self.exec_calls: list[tuple[str, float | None]] = []
        self.home_calls = 0
        self.sftp_calls = 0

    def home_dir(self) -> str:
        self.home_calls += 1
        if self.home_error is not None:
            raise self.home_error
        return self.home

    def exec(self, command: str, timeout=None, stdin_text=None) -> CommandResult:
        self.exec_calls.append((command, timeout))
        if self.exec_error is not None:
            raise self.exec_error
        if "pgrep -f" in command:
            return CommandResult(command, "", "", 0 if self.running else 1)
        if "find " in command:
            return CommandResult(command, self.find_output, self.find_stderr, self.find_exit)
        return CommandResult(command, "", "", 0)

    def _get_sftp(self):
        self.sftp_calls += 1
        if self.sftp is None:
            raise RuntimeError("SFTP недоступен")
        return self.sftp

    @property
    def commands(self) -> list[str]:
        return [call[0] for call in self.exec_calls]


def _ensure_dirs(fake: FakeSFTP, file_path: str) -> None:
    parts = posixpath.dirname(file_path).strip("/").split("/")
    current = ""
    for part in parts:
        current += "/" + part
        if current not in fake.entries:
            fake.add_dir(current)


def _make_ssh(
    text: str | bytes = ORIGINAL_LF,
    *,
    path: str = SETTINGS_PATH,
    running: bool = False,
) -> tuple[_GameSSH, FakeSFTP]:
    fake = FakeSFTP()
    data = text.encode("utf-8") if isinstance(text, str) else text
    _ensure_dirs(fake, path)
    fake.add_file(path, data)
    return _GameSSH(fake, running=running), fake


def _read_file(fake: FakeSFTP, path: str = SETTINGS_PATH) -> bytes:
    return fake.files_data[path]


def _read_text(fake: FakeSFTP, path: str = SETTINGS_PATH) -> str:
    return fake.files_data[path].decode("utf-8")


def _ini_values(text: str) -> dict[str, str]:
    values: dict[str, str] = {}
    for line in text.splitlines():
        if "=" in line and not line.lstrip().startswith((";", "#", "[")):
            key, _, value = line.partition("=")
            values[key.strip()] = value.strip()
    return values


def _no_tmp_files(fake: FakeSFTP) -> bool:
    return not any(name.endswith(".deckdeck.tmp") for name in fake.files_data)


class _OpenSSHLikeSFTP(FakeSFTP):
    """FakeSFTP как OpenSSH sftp-server: ``rename`` НЕ перезаписывает цель.

    * ``supports_posix_rename=True`` — есть расширение ``posix_rename``
      (перезаписывает существующий файл);
    * ``posix_rename_raises=True`` — ``posix_rename`` есть, но всегда падает
      (проверка fallback на ``rename`` / remove+rename);
    * ``supports_posix_remove=True`` — есть ``posix_remove``.
    """

    def __init__(
        self,
        *,
        supports_posix_rename: bool = True,
        posix_rename_raises: bool = False,
        supports_posix_remove: bool = False,
    ) -> None:
        super().__init__()
        self.posix_rename_raises = posix_rename_raises
        self.posix_rename_calls: list[tuple[str, str]] = []
        # не ``rename_calls`` — так называется счётчик базового FakeSFTP
        self.plain_rename_calls: list[tuple[str, str]] = []
        self.remove_calls: list[str] = []
        self.posix_remove_calls: list[str] = []
        if supports_posix_rename:
            self.posix_rename = self._posix_rename
        if supports_posix_remove:
            self.posix_remove = self._posix_remove

    def _posix_rename(self, old: str, new: str) -> None:
        self.posix_rename_calls.append((old, new))
        if self.posix_rename_raises:
            raise OSError("posix_rename failed")
        FakeSFTP.rename(self, old, new)

    def rename(self, old: str, new: str) -> None:
        self.plain_rename_calls.append((old, new))
        if posixpath.normpath(new) in self.entries:
            # OpenSSH: SSH_FXP_RENAME на существующий файл → Failure
            raise OSError("Failure")
        FakeSFTP.rename(self, old, new)

    def remove(self, path: str) -> None:
        self.remove_calls.append(path)
        super().remove(path)

    def _posix_remove(self, path: str) -> None:
        self.posix_remove_calls.append(path)
        FakeSFTP.remove(self, path)


class _FlakyReplaceSFTP(FakeSFTP):
    """``rename`` в ``target`` падает ``failures`` раз подряд, затем работает."""

    def __init__(self, target: str, failures: int = 2) -> None:
        super().__init__()
        self.target = target
        self.failures_left = failures
        self.rename_attempts: list[tuple[str, str]] = []

    def rename(self, old: str, new: str) -> None:
        self.rename_attempts.append((old, new))
        if new == self.target and self.failures_left > 0:
            self.failures_left -= 1
            raise OSError("disk full")
        super().rename(old, new)


class _NeverReplaceSFTP(FakeSFTP):
    """Полный отказ замены ``target``: posix_rename/rename/remove цели падают."""

    def __init__(self, target: str, *, with_posix_rename: bool = True) -> None:
        super().__init__()
        self.target = target
        self.posix_rename_calls: list[tuple[str, str]] = []
        self.rename_attempts: list[tuple[str, str]] = []
        if with_posix_rename:
            self.posix_rename = self._posix_rename

    def _posix_rename(self, old: str, new: str) -> None:
        self.posix_rename_calls.append((old, new))
        if new == self.target:
            raise OSError("posix_rename failed")
        FakeSFTP.rename(self, old, new)

    def rename(self, old: str, new: str) -> None:
        self.rename_attempts.append((old, new))
        if new == self.target:
            raise OSError("Failure")
        FakeSFTP.rename(self, old, new)

    def remove(self, path: str) -> None:
        if path == self.target:
            raise OSError("Permission denied")
        super().remove(path)


# ---------------------------------------------------------------------------
# ue_presets
# ---------------------------------------------------------------------------

class TestUePresets(unittest.TestCase):
    def test_three_presets_and_values(self) -> None:
        presets = ue_presets()
        self.assertEqual([p.id for p in presets], ["performance", "balanced", "quality"])
        self.assertTrue(all(isinstance(p, SettingsPreset) for p in presets))
        by_id = {p.id: p for p in presets}
        self.assertEqual(by_id["performance"].title, "Производительность")
        self.assertEqual(by_id["balanced"].title, "Баланс")
        self.assertEqual(by_id["quality"].title, "Качество")
        self.assertEqual(by_id["performance"].frame_limit, "40")
        self.assertEqual(by_id["balanced"].frame_limit, "60")
        self.assertEqual(by_id["quality"].frame_limit, "0 (без лимита)")
        self.assertEqual(by_id["performance"].quality_level, 0)
        self.assertEqual(by_id["balanced"].quality_level, 1)
        self.assertEqual(by_id["quality"].quality_level, 2)
        self.assertIn("50%", by_id["performance"].description)
        self.assertIn("40 FPS", by_id["performance"].description)
        self.assertIn("66%", by_id["balanced"].description)
        self.assertIn("60 FPS", by_id["balanced"].description)
        self.assertIn("100%", by_id["quality"].description)
        self.assertIn("без лимита", by_id["quality"].description)
        self.assertTrue(all(p.description for p in presets))
        # новый список при каждом вызове (мутация не влияет на следующие)
        presets[0].title = "changed"
        presets.pop()
        self.assertEqual(len(ue_presets()), 3)
        self.assertEqual(ue_presets()[0].title, "Производительность")


# ---------------------------------------------------------------------------
# find_game_settings
# ---------------------------------------------------------------------------

class TestFindGameSettings(unittest.TestCase):
    def test_find_in_game_library_and_main_library_dedupe(self) -> None:
        game_lib = "/run/media/deck/SD Card"
        game_file = (
            f"{game_lib}/steamapps/compatdata/990080/pfx/drive_c/users/steamuser/"
            "AppData/Local/Hogwarts Legacy/Saved/Config/WindowsNoEditor/GameUserSettings.ini"
        )
        main_file = (
            "/home/deck/.local/share/Steam/steamapps/compatdata/990080/pfx/drive_c/"
            "users/steamuser/AppData/Local/Hogwarts Legacy/Saved/Config/WindowsNoEditor/"
            "GameUserSettings.ini"
        )
        output = "\n".join(
            [
                game_file,
                "  " + game_file + "  ",  # дубль
                "",
                "relative/path/GameUserSettings.ini",
                "/home/deck/.../not_gameusersettings.ini",
                "/home/deck/foo/../GameUserSettings.ini",
                "garbage GameUserSettings.ini",
                main_file,
                main_file + "\r",
            ]
        )
        ssh = _GameSSH(find_output=output)
        files = find_game_settings(ssh, "990080", game_lib)
        self.assertEqual(
            files,
            [
                GameSettingsFile(
                    path=game_file,
                    kind="ue_gameusersettings",
                    label="Unreal Engine · GameUserSettings.ini",
                ),
                GameSettingsFile(
                    path=main_file,
                    kind="ue_gameusersettings",
                    label="Unreal Engine · GameUserSettings.ini",
                ),
            ],
        )
        self.assertEqual(len(ssh.exec_calls), 1)
        command = ssh.commands[0]
        self.assertIn("find ", command)
        self.assertIn("-maxdepth 7", command)
        self.assertIn("-type f", command)
        self.assertIn("-iname 'GameUserSettings.ini'", command)
        self.assertIn("2>/dev/null", command)
        self.assertIn("'%s/steamapps/compatdata/990080/pfx/drive_c/users/steamuser'" % game_lib, command)
        self.assertIn(
            "/home/deck/.local/share/Steam/steamapps/compatdata/990080/pfx/drive_c/users/steamuser",
            command,
        )
        self.assertLess(
            command.index("SD Card"), command.index("/home/deck/.local/share/Steam")
        )

    def test_find_without_library_path_uses_main_library_only(self) -> None:
        ssh = _GameSSH(find_output="")
        self.assertEqual(find_game_settings(ssh, "990080"), [])
        self.assertEqual(len(ssh.exec_calls), 1)
        command = ssh.commands[0]
        self.assertEqual(command.count("find "), 1)
        self.assertIn(
            "/home/deck/.local/share/Steam/steamapps/compatdata/990080/pfx/drive_c/users/steamuser",
            command,
        )

    def test_find_library_equals_main_library_not_duplicated(self) -> None:
        ssh = _GameSSH(find_output="")
        find_game_settings(ssh, "990080", "/home/deck/.local/share/Steam/")
        self.assertEqual(ssh.commands[0].count("find "), 1)
        # library_path с завершающим слешем нормализуется
        ssh2 = _GameSSH(find_output="")
        find_game_settings(ssh2, "990080", "/home/deck/.local/share/Steam")
        self.assertEqual(ssh2.commands[0].count("find "), 1)

    def test_find_errors(self) -> None:
        with self.assertRaises(GameSettingsError):
            find_game_settings(_GameSSH(exec_error=RuntimeError("ssh down")), "990080")
        with self.assertRaises(GameSettingsError):
            find_game_settings(_GameSSH(home_error=RuntimeError("no home")), "990080")
        with self.assertRaises(GameSettingsError):
            find_game_settings(_GameSSH(find_exit=1, find_stderr="find: denied"), "990080")
        for bad in ("", "abc", None, True, "../990080"):
            with self.subTest(bad=bad):
                ssh = _GameSSH()
                with self.assertRaises(GameSettingsError):
                    find_game_settings(ssh, bad)  # type: ignore[arg-type]
                self.assertEqual(ssh.exec_calls, [])

    def test_find_invalid_library_path(self) -> None:
        for bad_lib in ("relative/lib", "/lib/../other", "/lib\nrm -rf /", "~/Steam"):
            with self.subTest(bad_lib=bad_lib):
                ssh = _GameSSH()
                with self.assertRaises(GameSettingsError):
                    find_game_settings(ssh, "990080", bad_lib)
                self.assertEqual(ssh.exec_calls, [])


# ---------------------------------------------------------------------------
# game_process_running / read_game_settings / backup_path_for
# ---------------------------------------------------------------------------

class TestProcessRunningAndRead(unittest.TestCase):
    def test_game_process_running(self) -> None:
        running = _GameSSH(running=True)
        self.assertTrue(game_process_running(running, "990080"))
        self.assertEqual(len(running.exec_calls), 1)
        command = running.commands[0]
        self.assertEqual(command, "pgrep -f '[c]ompatdata/990080/' >/dev/null 2>&1")
        self.assertIn("[c]ompatdata/990080/", command)
        self.assertNotIn("pgrep -f compatdata/", command)

        # bracket-трюк: regex [c]ompatdata/... не матчит собственную командную
        # строку родительского bash, но матчит реальный процесс игры/префикса
        pattern = "[c]ompatdata/990080/"
        shell_cmdline = 'bash -c "pgrep -f \'[c]ompatdata/990080/\' >/dev/null 2>&1"'
        self.assertIn("[c]ompatdata/990080/", shell_cmdline)
        self.assertIsNone(re.search(pattern, shell_cmdline))
        real_process = (
            "/home/deck/.local/share/Steam/steamapps/compatdata/990080/pfx/"
            "drive_c/windows/system32/wineserver64"
        )
        self.assertIsNotNone(re.search(pattern, real_process))

        self.assertFalse(game_process_running(_GameSSH(running=False), "990080"))
        self.assertFalse(game_process_running(_GameSSH(exec_error=RuntimeError("ssh")), "990080"))
        # некорректный appid — False без exec
        for bad in ("abc", "", None, "990080; rm -rf /", "../1"):
            ssh = _GameSSH()
            self.assertFalse(game_process_running(ssh, bad))  # type: ignore[arg-type]
            self.assertEqual(ssh.exec_calls, [])

    def test_backup_path_for(self) -> None:
        self.assertEqual(backup_path_for(SETTINGS_PATH), SETTINGS_PATH + ".deckdeck.bak")

    def test_read_game_settings(self) -> None:
        ssh, _fake = _make_ssh(ORIGINAL_LF)
        self.assertEqual(read_game_settings(ssh, SETTINGS_PATH), ORIGINAL_LF)

        fake = FakeSFTP()
        path = "/home/deck/.local/share/Steam/steamapps/compatdata/7/pfx/x/GameUserSettings.ini"
        _ensure_dirs(fake, path)
        fake.add_file(path, b"bUseVSync=True\r\nnote=\xff\xfe\r\n")
        text = read_game_settings(_GameSSH(fake), path)
        self.assertEqual(text, "bUseVSync=True\r\nnote=\ufffd\ufffd\r\n")

    def test_read_errors(self) -> None:
        ssh, _ = _make_ssh(ORIGINAL_LF)
        with self.assertRaises(GameSettingsError):
            read_game_settings(ssh, SETTINGS_PATH.replace("GameUserSettings.ini", "Missing.ini"))
        with self.assertRaises(GameSettingsError):
            read_game_settings(_GameSSH(None), SETTINGS_PATH)
        for bad_path in ("", "relative/GameUserSettings.ini", "/tmp/x\n/y", None):
            with self.subTest(bad_path=bad_path):
                with self.assertRaises(GameSettingsError):
                    read_game_settings(ssh, bad_path)  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# Применение пресетов
# ---------------------------------------------------------------------------

class TestApplyUePreset(unittest.TestCase):
    def _assert_all_preset_values(self, text: str, preset_id: str) -> None:
        values = _ini_values(text)
        expected = {
            "performance": (0, "50.000000", "40.000000"),
            "balanced": (1, "66.000000", "60.000000"),
            "quality": (2, "100.000000", "0.000000"),
        }[preset_id]
        level, resolution, limit = expected
        self.assertEqual(values["sg.ResolutionQuality"], resolution)
        for key in QUALITY_KEYS:
            self.assertEqual(values[key], str(level), key)
        for key in RAYTRACING_KEYS:
            self.assertEqual(values[key], "0", key)
        self.assertEqual(values["bUseVSync"], "False")
        self.assertEqual(values["bUseDynamicResolution"], "False")
        self.assertEqual(values["FrameRateLimit"], limit)

    def test_apply_each_preset_on_realistic_file(self) -> None:
        for preset_id in ("performance", "balanced", "quality"):
            with self.subTest(preset=preset_id):
                ssh, fake = _make_ssh(ORIGINAL_LF)
                result = apply_ue_preset(ssh, SETTINGS_PATH, preset_id)
                text = _read_text(fake)

                self.assertEqual(result["preset"], preset_id)
                self.assertEqual(result["backup"], BACKUP_PATH)
                self.assertTrue(result["state"]["has_backup"])
                self.assertEqual(result["state"]["preset"], preset_id)
                self.assertIsInstance(result["changed"], dict)
                self._assert_all_preset_values(text, preset_id)

                # бэкап создан ДО изменения и содержит оригинал байт-в-байт
                self.assertIn(BACKUP_PATH, fake.entries)
                self.assertEqual(_read_file(fake, BACKUP_PATH), ORIGINAL_LF.encode("utf-8"))
                self.assertTrue(_no_tmp_files(fake))

                # прочие строки/секции/порядок сохранены
                self.assertIn("ResolutionSizeX=1280", text)
                self.assertIn("AudioQualityLevel=0", text)
                self.assertIn("; player comment line", text)
                self.assertIn("r.CustomLine=keep me", text)
                self.assertIn("[Branding]\nBrandingImage=None\n", text)
                self.assertIn("[/Script/Engine.RendererSettings]\nr.DefaultFeature.AntiAliasing=2\n", text)
                for line in ORIGINAL_LF.splitlines():
                    if line and "=" in line and not line.startswith(("sg.", "FrameRateLimit")) and not line.startswith("bUseVSync") and not line.startswith("bUseDynamicResolution"):
                        self.assertIn(line, text.splitlines())
                # ключи не задублированы
                for key in ("sg.ResolutionQuality", "sg.ShadowQuality", "FrameRateLimit", "bUseVSync", "bUseDynamicResolution"):
                    self.assertEqual(text.count(key + "="), 1, key)

    def test_changed_report_and_in_place_line_update(self) -> None:
        ssh, fake = _make_ssh(ORIGINAL_LF)
        result = apply_ue_preset(ssh, SETTINGS_PATH, "performance")
        changed = result["changed"]
        self.assertEqual(changed["sg.ResolutionQuality"], ["66.000000", "50.000000"])
        self.assertEqual(changed["sg.ViewDistanceQuality"], ["2", "0"])
        self.assertEqual(changed["sg.ShadowQuality"], ["1", "0"])
        self.assertEqual(changed["sg.PopulationQuality"] if "sg.PopulationQuality" in changed else "absent", "absent")
        self.assertEqual(changed["sg.RaytracingQuality"], ["1", "0"])
        self.assertEqual(changed["FrameRateLimit"], ["120.000000", "40.000000"])
        # уже совпадающие значения не считаются изменёнными
        self.assertNotIn("bUseVSync", changed)
        self.assertNotIn("bUseDynamicResolution", changed)
        self.assertNotIn("sg.RaytracingReflectionsQuality", changed)
        self.assertNotIn("sg.RaytracingShadowsQuality", changed)
        self.assertEqual(len(changed), 13)
        # изменённые строки остались на своих местах
        lines = _read_text(fake).splitlines()
        orig_lines = ORIGINAL_LF.splitlines()
        self.assertEqual(len(lines), len(orig_lines))
        for key in changed:
            index_orig = next(i for i, line in enumerate(orig_lines) if line.startswith(key + "="))
            index_new = next(i for i, line in enumerate(lines) if line.startswith(key + "="))
            self.assertEqual(index_orig, index_new, key)

    def test_preset_changes_multiline_crlf_preserved(self) -> None:
        original = ORIGINAL_LF.replace("\n", "\r\n")
        ssh, fake = _make_ssh(original)
        result = apply_ue_preset(ssh, SETTINGS_PATH, "balanced")
        raw = _read_file(fake)
        self.assertEqual(result["state"]["preset"], "balanced")
        # все переводы строк — CRLF, одиночных LF нет
        self.assertNotIn(b"\n", raw.replace(b"\r\n", b""))
        self.assertEqual(raw.count(b"\r\n"), original.count("\r\n"))
        text = raw.decode("utf-8")
        self.assertEqual(text, _read_text(fake))
        self.assertIn("\r\n[ScalabilityGroups]\r\nsg.ResolutionQuality=66.000000\r\n", text)
        self.assertIn("\r\nFrameRateLimit=60.000000\r\n", text)
        self.assertEqual(_read_file(fake, BACKUP_PATH), original.encode("utf-8"))

    def test_idempotent_repeat_and_backup_preserved_between_presets(self) -> None:
        ssh, fake = _make_ssh(ORIGINAL_LF)
        first = apply_ue_preset(ssh, SETTINGS_PATH, "balanced")
        self.assertTrue(first["changed"])
        file_after_first = _read_file(fake, SETTINGS_PATH)
        backup_after_first = _read_file(fake, BACKUP_PATH)
        renames_after_first = len(fake.rename_calls)

        second = apply_ue_preset(ssh, SETTINGS_PATH, "balanced")
        self.assertEqual(second["changed"], {})
        self.assertEqual(second["preset"], "balanced")
        self.assertEqual(second["backup"], BACKUP_PATH)
        self.assertEqual(second["state"]["preset"], "balanced")
        self.assertTrue(second["state"]["has_backup"])
        self.assertEqual(_read_file(fake, SETTINGS_PATH), file_after_first)
        self.assertEqual(_read_file(fake, BACKUP_PATH), backup_after_first)
        # идемпотентное применение не перезаписывает файл
        self.assertEqual(len(fake.rename_calls), renames_after_first)

        # другой пресет после первого — бэкап остаётся оригинальным
        third = apply_ue_preset(ssh, SETTINGS_PATH, "performance")
        self.assertEqual(third["state"]["preset"], "performance")
        self.assertEqual(_read_file(fake, BACKUP_PATH), ORIGINAL_LF.encode("utf-8"))
        self.assertEqual(third["state"]["values"]["sg.ResolutionQuality"], 50.0)
        self.assertEqual(third["state"]["values"]["FrameRateLimit"], 40.0)

        fourth = apply_ue_preset(ssh, SETTINGS_PATH, "quality")
        self.assertEqual(fourth["state"]["preset"], "quality")
        self.assertEqual(fourth["state"]["values"]["sg.ResolutionQuality"], 100.0)
        self.assertEqual(fourth["state"]["values"]["FrameRateLimit"], 0.0)
        self.assertEqual(fourth["state"]["values"]["sg.ShadowQuality"], 2)
        self.assertEqual(_read_file(fake, BACKUP_PATH), ORIGINAL_LF.encode("utf-8"))
        self._assert_all_preset_values(_read_text(fake), "quality")

    def test_state_values_typed(self) -> None:
        ssh, fake = _make_ssh(ORIGINAL_LF)
        state = ue_preset_state(ssh, SETTINGS_PATH)
        self.assertEqual(state["preset"], "custom")
        self.assertFalse(state["has_backup"])
        values = state["values"]
        self.assertEqual(values["sg.ShadowQuality"], 1)
        self.assertIsInstance(values["sg.ShadowQuality"], int)
        self.assertEqual(values["sg.ResolutionQuality"], 66.0)
        self.assertEqual(values["FrameRateLimit"], 120.0)
        self.assertIs(values["bUseVSync"], False)
        self.assertIs(values["bUseDynamicResolution"], False)
        self.assertEqual(values["sg.RaytracingQuality"], 1)
        self.assertEqual(values["sg.PopulationQuality"], 0)
        # отсутствующие в файле ключи не попадают в values
        self.assertTrue(all(isinstance(k, str) for k in values))

    def test_state_unknown_when_no_keys(self) -> None:
        ssh, fake = _make_ssh("[/Script/Engine.GameUserSettings]\nFrameRateLimit=60.000000\nbUseVSync=False\n")
        state = ue_preset_state(ssh, SETTINGS_PATH)
        self.assertEqual(state["preset"], "unknown")
        self.assertEqual(state["has_backup"], False)
        self.assertEqual(set(state["values"]), {"FrameRateLimit", "bUseVSync"})

        ssh2, fake2 = _make_ssh("[Branding]\nBrandingImage=None\n")
        state2 = ue_preset_state(ssh2, SETTINGS_PATH)
        self.assertEqual(state2, {"preset": "unknown", "has_backup": False, "values": {}})

    def test_state_has_backup_detected(self) -> None:
        ssh, fake = _make_ssh(ORIGINAL_LF)
        fake.add_file(BACKUP_PATH, b"old backup")
        state = ue_preset_state(ssh, SETTINGS_PATH)
        self.assertTrue(state["has_backup"])
        self.assertEqual(state["preset"], "custom")

    def test_state_majority_and_tie(self) -> None:
        # 9 ключей = 1, ResolutionQuality=100 (2), один ключ = 0 → большинство balanced
        lines = ["[ScalabilityGroups]", "sg.ResolutionQuality=100.000000"]
        for index, key in enumerate(QUALITY_KEYS):
            lines.append(f"{key}={'0' if index == 0 else '1'}")
        ssh, _ = _make_ssh("\n".join(lines) + "\n")
        self.assertEqual(ue_preset_state(ssh, SETTINGS_PATH)["preset"], "balanced")

        # ничья 5/2, 5/1, 1/0 + ResolutionQuality=50 (0): большинства нет → custom
        values = [2, 2, 2, 2, 2, 1, 1, 1, 1, 1, 0]
        text = "\n".join(
            [
                "[ScalabilityGroups]",
                "sg.ResolutionQuality=50.000000",
                *[f"{key}={val}" for key, val in zip(QUALITY_KEYS, values)],
                "[/Script/Engine.GameUserSettings]",
                "FrameRateLimit=60.000000",
            ]
        ) + "\n"
        ssh_tie, _ = _make_ssh(text)
        self.assertEqual(ue_preset_state(ssh_tie, SETTINGS_PATH)["preset"], "custom")

        # значение вне 0/1/2 (например 3) не голосует и мешает большинству
        lines3 = ["[ScalabilityGroups]", "sg.ResolutionQuality=66.000000"]
        for index, key in enumerate(QUALITY_KEYS):
            lines3.append(f"{key}={3 if index < 6 else 1}")
        ssh3, _ = _make_ssh("\n".join(lines3) + "\n")
        # counts[1] = 5 + res = 6, present = 12 → 6*2 <= 12 → custom
        self.assertEqual(ue_preset_state(ssh3, SETTINGS_PATH)["preset"], "custom")

    def test_missing_sections_created(self) -> None:
        # только секция GameUserSettings → создаётся ScalabilityGroups
        original = "[/Script/Engine.GameUserSettings]\nFrameRateLimit=60.000000\nResolutionSizeX=1280\n"
        ssh, fake = _make_ssh(original)
        result = apply_ue_preset(ssh, SETTINGS_PATH, "balanced")
        text = _read_text(fake)
        self.assertEqual(result["state"]["preset"], "balanced")
        self.assertIn("[ScalabilityGroups]", text)
        self.assertLess(text.index("[/Script/Engine.GameUserSettings]"), text.index("[ScalabilityGroups]"))
        self.assertIn("ResolutionSizeX=1280", text)
        self.assertIn("FrameRateLimit=60.000000", text)
        # bUseVSync/bUseDynamicResolution добавлены в конец существующей секции GUS
        self.assertLess(text.index("ResolutionSizeX=1280"), text.index("bUseVSync=False"))
        self.assertLess(text.index("bUseVSync=False"), text.index("bUseDynamicResolution=False"))
        self.assertLess(text.index("bUseDynamicResolution=False"), text.index("[ScalabilityGroups]"))
        self.assertEqual(text.count("FrameRateLimit=60.000000"), 1)
        self.assertEqual(len(_read_text(fake).splitlines()), len(text.splitlines()))
        for key in QUALITY_KEYS:
            self.assertEqual(text.count(key + "="), 1, key)

        # только ScalabilityGroups → создаётся /Script/Engine.GameUserSettings
        original2 = (
            "[ScalabilityGroups]\n"
            + "\n".join(f"{key}=1" for key in QUALITY_KEYS)
            + "\nsg.ResolutionQuality=66.000000\nsg.RaytracingQuality=0\n"
            "sg.RaytracingReflectionsQuality=0\nsg.RaytracingShadowsQuality=0\n"
        )
        ssh2, fake2 = _make_ssh(original2)
        result2 = apply_ue_preset(ssh2, SETTINGS_PATH, "performance")
        text2 = _read_text(fake2)
        self.assertEqual(result2["state"]["preset"], "performance")
        self.assertIn("[/Script/Engine.GameUserSettings]", text2)
        self.assertIn("bUseVSync=False", text2)
        self.assertIn("bUseDynamicResolution=False", text2)
        self.assertIn("FrameRateLimit=40.000000", text2)
        for key in QUALITY_KEYS:
            self.assertEqual(text2.count(key + "="), 1, key)
        # созданная секция идёт после существующей
        self.assertLess(text2.index("[ScalabilityGroups]"), text2.index("[/Script/Engine.GameUserSettings]"))

    def test_both_sections_created_in_nonempty_file(self) -> None:
        ssh, fake = _make_ssh("; config\n[Branding]\nBrandingImage=None\n")
        result = apply_ue_preset(ssh, SETTINGS_PATH, "balanced")
        text = _read_text(fake)
        self.assertEqual(result["state"]["preset"], "balanced")
        self.assertIn("; config\n[Branding]\nBrandingImage=None\n", text)
        self.assertIn("[ScalabilityGroups]", text)
        self.assertIn("[/Script/Engine.GameUserSettings]", text)
        self._assert_all_preset_values(text, "balanced")
        self.assertEqual(text.count("[ScalabilityGroups]"), 1)
        self.assertEqual(text.count("[/Script/Engine.GameUserSettings]"), 1)

    def test_keys_in_wrong_section_updated_without_duplication(self) -> None:
        original = (
            "[OtherSection]\r\n"
            "sg.ShadowQuality=2\r\n"
            "FrameRateLimit=99.000000\r\n"
            "bUseVSync=True\r\n"
            "KeepMe=1\r\n"
            "\r\n"
            "[/Script/Engine.GameUserSettings]\r\n"
            "ResolutionSizeX=1280\r\n"
            "\r\n"
            "[ScalabilityGroups]\r\n"
            "sg.ResolutionQuality=66.000000\r\n"
        )
        ssh, fake = _make_ssh(original)
        result = apply_ue_preset(ssh, SETTINGS_PATH, "balanced")
        text = _read_text(fake)
        # ключи из «чужих» секций обновлены на месте, не задублированы
        self.assertEqual(text.count("sg.ShadowQuality="), 1)
        self.assertIn("[OtherSection]\r\nsg.ShadowQuality=1\r\nFrameRateLimit=60.000000\r\nbUseVSync=False\r\nKeepMe=1\r\n", text)
        self.assertEqual(text.count("FrameRateLimit="), 1)
        self.assertEqual(text.count("bUseVSync="), 1)
        # отсутствующие ключи добавлены в нужные секции
        self.assertEqual(text.count("sg.ViewDistanceQuality=1"), 1)
        self.assertEqual(text.count("bUseDynamicResolution=False"), 1)
        self.assertLess(text.index("ResolutionSizeX=1280"), text.index("bUseDynamicResolution=False"))
        self.assertLess(text.index("bUseDynamicResolution=False"), text.index("[ScalabilityGroups]"))
        changed = result["changed"]
        self.assertEqual(changed["sg.ShadowQuality"], ["2", "1"])
        self.assertEqual(changed["FrameRateLimit"], ["99.000000", "60.000000"])
        self.assertEqual(changed["bUseVSync"], ["True", "False"])
        self.assertNotIn("sg.ResolutionQuality", changed)
        self.assertEqual(result["state"]["preset"], "balanced")
        self.assertEqual(result["state"]["values"]["sg.ShadowQuality"], 1)
        self.assertEqual(result["state"]["values"]["FrameRateLimit"], 60.0)
        # CRLF сохранён
        self.assertNotIn(b"\n", _read_file(fake).replace(b"\r\n", b""))
        self.assertTrue(_no_tmp_files(fake))

    def test_prefers_target_section_occurrence(self) -> None:
        original = (
            "[OtherSection]\n"
            "sg.ShadowQuality=2\n"
            "[ScalabilityGroups]\n"
            "sg.ShadowQuality=1\n"
            + "\n".join(f"{k}=1" for k in QUALITY_KEYS if k != "sg.ShadowQuality")
            + "\nsg.ResolutionQuality=66.000000\n"
            "[/Script/Engine.GameUserSettings]\nFrameRateLimit=60.000000\n"
        )
        ssh, fake = _make_ssh(original)
        result = apply_ue_preset(ssh, SETTINGS_PATH, "quality")
        text = _read_text(fake)
        lines = text.splitlines()
        # обновлено вхождение в целевой секции; чужое (OtherSection) не тронуто
        self.assertEqual(lines[lines.index("[OtherSection]") + 1], "sg.ShadowQuality=2")
        idx_scal = lines.index("[ScalabilityGroups]")
        self.assertEqual(lines[idx_scal + 1], "sg.ShadowQuality=2")  # было 1 → стало 2
        self.assertEqual(text.count("sg.ShadowQuality="), 2)
        self.assertEqual(result["changed"]["sg.ShadowQuality"], ["1", "2"])
        self.assertEqual(result["state"]["values"]["sg.ShadowQuality"], 2)
        self.assertEqual(result["state"]["preset"], "quality")

    def test_existing_key_formatting_case_and_changed_report(self) -> None:
        original = (
            "[ScalabilityGroups]\n"
            "  sg.ResolutionQuality = 66.0  \n"
            "sg.shadowquality=1\n"
            "[/Script/Engine.GameUserSettings]\n"
            "FrameRateLimit = 60\n"
            "bUseVSync=true\n"
        )
        ssh, fake = _make_ssh(original)
        result = apply_ue_preset(ssh, SETTINGS_PATH, "balanced")
        lines = _read_text(fake).splitlines()
        self.assertIn("  sg.ResolutionQuality = 66.000000", lines)
        self.assertIn("sg.shadowquality=1", lines)  # значение совпало — строка не тронута
        self.assertIn("FrameRateLimit = 60.000000", lines)
        self.assertIn("bUseVSync=False", lines)
        changed = result["changed"]
        self.assertEqual(changed["sg.ResolutionQuality"], ["66.0", "66.000000"])
        self.assertEqual(changed["FrameRateLimit"], ["60", "60.000000"])
        self.assertEqual(changed["bUseVSync"], ["true", "False"])
        self.assertNotIn("sg.ShadowQuality", changed)
        self.assertEqual(result["state"]["preset"], "balanced")

    def test_direct_text_transform_preserves_bom_crlf_no_trailing_newline(self) -> None:
        original = "\ufeff[ScalabilityGroups]\r\nsg.ResolutionQuality=66.000000\r\nFrameRateLimit=60.000000"
        # FrameRateLimit не в целевой секции, но есть в файле — обновится на месте
        new_text, changed = _apply_preset_text(original, "performance")
        self.assertTrue(new_text.startswith("\ufeff"))
        self.assertNotIn("\n", new_text.replace("\r\n", ""))
        self.assertFalse(new_text.endswith(("\n", "\r")))
        self.assertIn("sg.ResolutionQuality=50.000000\r\n", new_text)
        self.assertIn("FrameRateLimit=40.000000", new_text)
        self.assertIn("sg.ShadowQuality=0\r\n", new_text)
        self.assertTrue(new_text.endswith("[/Script/Engine.GameUserSettings]\r\nbUseVSync=False\r\nbUseDynamicResolution=False"))
        self.assertEqual(changed["sg.ResolutionQuality"], ["66.000000", "50.000000"])
        self.assertEqual(changed["FrameRateLimit"], ["60.000000", "40.000000"])

    def test_direct_text_transform_empty_and_lf(self) -> None:
        new_text, changed = _apply_preset_text("", "balanced")
        self.assertIn("[ScalabilityGroups]\n", new_text)
        self.assertIn("[/Script/Engine.GameUserSettings]\n", new_text)
        self.assertIn("sg.ResolutionQuality=66.000000\n", new_text)
        self.assertIn("FrameRateLimit=60.000000", new_text)
        self.assertEqual(len(changed), 18)
        # LF сохраняется, если исходник был LF с завершающим переводом строки
        lf_text = "[/Script/Engine.GameUserSettings]\nResolutionSizeX=1280\n"
        out, _changed = _apply_preset_text(lf_text, "quality")
        self.assertNotIn("\r", out)
        self.assertTrue(out.endswith("\n"))

    def test_existing_tmp_or_other_files_not_touched(self) -> None:
        ssh, fake = _make_ssh(ORIGINAL_LF)
        other_path = SETTINGS_PATH.replace("990080", "440")
        _ensure_dirs(fake, other_path)
        fake.add_file(other_path, b"other game settings\n")
        apply_ue_preset(ssh, SETTINGS_PATH, "performance")
        self.assertEqual(_read_file(fake, other_path), b"other game settings\n")
        self.assertNotIn(backup_path_for(other_path), fake.entries)


# ---------------------------------------------------------------------------
# Защита: запущенная игра, небезопасные пути, неверный пресет
# ---------------------------------------------------------------------------

class TestApplyProtection(unittest.TestCase):
    def test_running_game_refused(self) -> None:
        ssh, fake = _make_ssh(ORIGINAL_LF, running=True)
        with self.assertRaises(GameSettingsError) as ctx:
            apply_ue_preset(ssh, SETTINGS_PATH, "balanced", appid="990080")
        self.assertEqual(
            str(ctx.exception),
            "Игра запущена — закройте игру перед изменением настроек "
            "(иначе она перезапишет файл при выходе)",
        )
        self.assertEqual(_read_file(fake, SETTINGS_PATH), ORIGINAL_LF.encode("utf-8"))
        self.assertNotIn(BACKUP_PATH, fake.entries)
        self.assertEqual(ssh.sftp_calls, 0)
        self.assertEqual(len(ssh.exec_calls), 1)
        self.assertEqual(ssh.commands[0], "pgrep -f '[c]ompatdata/990080/' >/dev/null 2>&1")

    def test_check_running_false_or_no_appid_skips_pgrep(self) -> None:
        ssh, fake = _make_ssh(ORIGINAL_LF, running=True)
        result = apply_ue_preset(ssh, SETTINGS_PATH, "balanced", appid="990080", check_running=False)
        self.assertEqual(result["state"]["preset"], "balanced")
        self.assertEqual(ssh.exec_calls, [])

        ssh2, fake2 = _make_ssh(ORIGINAL_LF, running=True)
        result2 = apply_ue_preset(ssh2, SETTINGS_PATH, "balanced")
        self.assertEqual(result2["state"]["preset"], "balanced")
        self.assertEqual(ssh2.exec_calls, [])

    def test_invalid_preset(self) -> None:
        for bad in ("ultra", "", None, "low", 1):
            with self.subTest(bad=bad):
                ssh, fake = _make_ssh(ORIGINAL_LF)
                with self.assertRaises(GameSettingsError) as ctx:
                    apply_ue_preset(ssh, SETTINGS_PATH, bad)  # type: ignore[arg-type]
                self.assertIn("пресет", str(ctx.exception).lower())
                self.assertEqual(ssh.exec_calls, [])
                self.assertEqual(ssh.sftp_calls, 0)
                self.assertEqual(_read_file(fake, SETTINGS_PATH), ORIGINAL_LF.encode("utf-8"))

    def test_invalid_paths(self) -> None:
        bad_paths = (
            "",
            "relative/.../compatdata/990080/GameUserSettings.ini",
            "/home/deck/GameUserSettings.ini",
            "/home/deck/.local/share/Steam/steamapps/compatdata/990080/pfx/OtherSettings.ini",
            "/home/deck/.local/share/Steam/steamapps/compatdata/990080/pfx/GameUserSettings.ini.bak",
            "/home/deck/steamapps/compatdata/../compatdata/990080/GameUserSettings.ini",
            "/home/deck/compatdata/990080/GameUserSettings.ini\nrm -rf /",
            None,
        )
        for bad in bad_paths:
            with self.subTest(path=bad):
                ssh, fake = _make_ssh(ORIGINAL_LF)
                with self.assertRaises(GameSettingsError):
                    apply_ue_preset(ssh, bad, "balanced", appid="990080")  # type: ignore[arg-type]
                self.assertEqual(ssh.exec_calls, [])
                self.assertEqual(ssh.sftp_calls, 0)
                self.assertEqual(_read_file(fake, SETTINGS_PATH), ORIGINAL_LF.encode("utf-8"))

    def test_missing_file_raises(self) -> None:
        fake = FakeSFTP()
        _ensure_dirs(fake, SETTINGS_PATH)
        ssh = _GameSSH(fake)
        with self.assertRaises(GameSettingsError) as ctx:
            apply_ue_preset(ssh, SETTINGS_PATH, "balanced")
        self.assertIn("не найден", str(ctx.exception).lower())
        self.assertNotIn(BACKUP_PATH, fake.entries)

    def test_write_failure_restores_from_backup(self) -> None:
        # rename в целевой файл падает дважды (попытка + после удаления цели),
        # поэтому запись пресета срывается; оригинал восстанавливается из бэкапа.
        fake = _FlakyReplaceSFTP(SETTINGS_PATH, failures=2)
        _ensure_dirs(fake, SETTINGS_PATH)
        fake.add_file(SETTINGS_PATH, ORIGINAL_LF.encode("utf-8"))
        ssh = _GameSSH(fake)

        with self.assertRaises(GameSettingsError) as ctx:
            apply_ue_preset(ssh, SETTINGS_PATH, "performance")
        self.assertIn("Не удалось сохранить настройки", str(ctx.exception))
        # попытка записи была, оригинал восстановлен из бэкапа
        self.assertEqual(fake.failures_left, 0)
        self.assertEqual(_read_file(fake, SETTINGS_PATH), ORIGINAL_LF.encode("utf-8"))
        self.assertEqual(_read_file(fake, BACKUP_PATH), ORIGINAL_LF.encode("utf-8"))
        self.assertTrue(_no_tmp_files(fake))
        # восстановление тоже шло через атомарный tmp+rename
        self.assertGreaterEqual(
            fake.rename_attempts.count((TMP_PATH, SETTINGS_PATH)), 3
        )

    def test_backup_write_failure_aborts_before_modification(self) -> None:
        class _FailBackupSFTP(FakeSFTP):
            def open(self, path, mode="r", bufsize=-1):
                if mode == "wb" and path.endswith(".deckdeck.bak" + ".deckdeck.tmp"):
                    raise OSError("read-only fs")
                return super().open(path, mode, bufsize)

        fake = _FailBackupSFTP()
        _ensure_dirs(fake, SETTINGS_PATH)
        fake.add_file(SETTINGS_PATH, ORIGINAL_LF.encode("utf-8"))
        ssh = _GameSSH(fake)
        with self.assertRaises(GameSettingsError) as ctx:
            apply_ue_preset(ssh, SETTINGS_PATH, "balanced")
        self.assertIn("резервную копию", str(ctx.exception).lower())
        self.assertEqual(_read_file(fake, SETTINGS_PATH), ORIGINAL_LF.encode("utf-8"))
        self.assertNotIn(BACKUP_PATH, fake.entries)
        self.assertTrue(_no_tmp_files(fake))


# ---------------------------------------------------------------------------
# Восстановление
# ---------------------------------------------------------------------------

class TestRestoreUeSettings(unittest.TestCase):
    def test_restore_returns_original_and_removes_backup(self) -> None:
        ssh, fake = _make_ssh(ORIGINAL_LF)
        apply_ue_preset(ssh, SETTINGS_PATH, "performance")
        self.assertIn(BACKUP_PATH, fake.entries)
        self.assertEqual(ue_preset_state(ssh, SETTINGS_PATH)["has_backup"], True)

        self.assertTrue(restore_ue_settings(ssh, SETTINGS_PATH))
        self.assertEqual(_read_file(fake, SETTINGS_PATH), ORIGINAL_LF.encode("utf-8"))
        self.assertNotIn(BACKUP_PATH, fake.entries)
        self.assertTrue(_no_tmp_files(fake))
        state = ue_preset_state(ssh, SETTINGS_PATH)
        self.assertFalse(state["has_backup"])
        self.assertEqual(state["preset"], "custom")

        # повторное восстановление — бэкапа уже нет
        with self.assertRaises(GameSettingsError) as ctx:
            restore_ue_settings(ssh, SETTINGS_PATH)
        self.assertEqual(str(ctx.exception), "Резервная копия настроек не найдена")

    def test_restore_without_backup_raises(self) -> None:
        ssh, fake = _make_ssh(ORIGINAL_LF)
        with self.assertRaises(GameSettingsError) as ctx:
            restore_ue_settings(ssh, SETTINGS_PATH)
        self.assertEqual(str(ctx.exception), "Резервная копия настроек не найдена")
        self.assertEqual(_read_file(fake, SETTINGS_PATH), ORIGINAL_LF.encode("utf-8"))

    def test_restore_refuses_when_game_running(self) -> None:
        ssh, fake = _make_ssh(ORIGINAL_LF)
        apply_ue_preset(ssh, SETTINGS_PATH, "balanced")
        modified = _read_file(fake, SETTINGS_PATH)
        ssh.running = True
        with self.assertRaises(GameSettingsError) as ctx:
            restore_ue_settings(ssh, SETTINGS_PATH, appid="990080")
        self.assertIn("Игра запущена", str(ctx.exception))
        self.assertEqual(_read_file(fake, SETTINGS_PATH), modified)
        self.assertIn(BACKUP_PATH, fake.entries)

        # check_running=False → восстанавливает, несмотря на running
        self.assertTrue(restore_ue_settings(ssh, SETTINGS_PATH, appid="990080", check_running=False))
        self.assertEqual(_read_file(fake, SETTINGS_PATH), ORIGINAL_LF.encode("utf-8"))
        self.assertNotIn(BACKUP_PATH, fake.entries)

    def test_restore_invalid_path(self) -> None:
        ssh, fake = _make_ssh(ORIGINAL_LF)
        for bad in ("relative/GameUserSettings.ini", "/home/deck/GameUserSettings.ini", "/x/compatdata/1/Other.ini"):
            with self.subTest(bad=bad):
                with self.assertRaises(GameSettingsError):
                    restore_ue_settings(ssh, bad)
                self.assertEqual(ssh.exec_calls, [])

    def test_restore_write_failure_keeps_backup(self) -> None:
        fake = _NeverReplaceSFTP(SETTINGS_PATH)
        _ensure_dirs(fake, SETTINGS_PATH)
        fake.add_file(SETTINGS_PATH, b"modified settings\n")
        _ensure_dirs(fake, BACKUP_PATH)
        fake.add_file(BACKUP_PATH, b"original settings\n")
        ssh = _GameSSH(fake)
        with self.assertRaises(GameSettingsError) as ctx:
            restore_ue_settings(ssh, SETTINGS_PATH)
        self.assertIn("Не удалось восстановить", str(ctx.exception))
        self.assertEqual(_read_file(fake, SETTINGS_PATH), b"modified settings\n")
        self.assertIn(BACKUP_PATH, fake.entries)
        self.assertEqual(_read_file(fake, BACKUP_PATH), b"original settings\n")
        self.assertTrue(_no_tmp_files(fake))


# ---------------------------------------------------------------------------
# Замена существующего файла на OpenSSH sftp-server (posix_rename / fallback)
# ---------------------------------------------------------------------------

class TestAtomicReplaceOpenSSH(unittest.TestCase):
    def _setup(self, fake: FakeSFTP) -> None:
        _ensure_dirs(fake, SETTINGS_PATH)
        fake.add_file(SETTINGS_PATH, ORIGINAL_LF.encode("utf-8"))

    def test_posix_rename_used_when_available(self) -> None:
        fake = _OpenSSHLikeSFTP(supports_posix_rename=True)
        self._setup(fake)
        ssh = _GameSSH(fake)

        result = apply_ue_preset(ssh, SETTINGS_PATH, "performance")
        self.assertEqual(result["state"]["preset"], "performance")
        # обычный rename не использовался: всё заменено через posix_rename
        self.assertEqual(fake.plain_rename_calls, [])
        self.assertIn((BACKUP_PATH + ".deckdeck.tmp", BACKUP_PATH), fake.posix_rename_calls)
        self.assertIn((TMP_PATH, SETTINGS_PATH), fake.posix_rename_calls)
        self.assertEqual(_read_file(fake, BACKUP_PATH), ORIGINAL_LF.encode("utf-8"))
        text = _read_text(fake)
        self.assertIn("sg.ResolutionQuality=50.000000", text)
        self.assertIn("FrameRateLimit=40.000000", text)
        self.assertTrue(_no_tmp_files(fake))

        # restore тоже перезаписывает существующий файл через posix_rename
        self.assertTrue(restore_ue_settings(ssh, SETTINGS_PATH))
        self.assertEqual(_read_file(fake, SETTINGS_PATH), ORIGINAL_LF.encode("utf-8"))
        self.assertNotIn(BACKUP_PATH, fake.entries)
        self.assertEqual(fake.plain_rename_calls, [])
        self.assertIn((TMP_PATH, SETTINGS_PATH), fake.posix_rename_calls)
        self.assertTrue(_no_tmp_files(fake))

    def test_fallback_remove_and_rename_without_posix_rename(self) -> None:
        fake = _OpenSSHLikeSFTP(supports_posix_rename=False)
        self._setup(fake)
        ssh = _GameSSH(fake)

        result = apply_ue_preset(ssh, SETTINGS_PATH, "balanced")
        self.assertEqual(result["state"]["preset"], "balanced")
        self.assertEqual(fake.posix_rename_calls, [])
        # первая попытка rename(tmp→target) упала на существующей цели,
        # затем цель удалена и rename повторён
        self.assertIn(SETTINGS_PATH, fake.remove_calls)
        self.assertGreaterEqual(fake.plain_rename_calls.count((TMP_PATH, SETTINGS_PATH)), 2)
        text = _read_text(fake)
        self.assertIn("sg.ResolutionQuality=66.000000", text)
        self.assertIn("FrameRateLimit=60.000000", text)
        self.assertEqual(_read_file(fake, BACKUP_PATH), ORIGINAL_LF.encode("utf-8"))
        self.assertTrue(_no_tmp_files(fake))

        # restore на существующем файле тоже проходит через remove+rename
        removes_before = len(fake.remove_calls)
        self.assertTrue(restore_ue_settings(ssh, SETTINGS_PATH))
        self.assertEqual(_read_file(fake, SETTINGS_PATH), ORIGINAL_LF.encode("utf-8"))
        self.assertNotIn(BACKUP_PATH, fake.entries)
        self.assertIn(SETTINGS_PATH, fake.remove_calls[removes_before:])
        self.assertTrue(_no_tmp_files(fake))

    def test_posix_rename_error_falls_back_and_posix_remove_used(self) -> None:
        fake = _OpenSSHLikeSFTP(
            supports_posix_rename=True,
            posix_rename_raises=True,
            supports_posix_remove=True,
        )
        self._setup(fake)
        ssh = _GameSSH(fake)

        result = apply_ue_preset(ssh, SETTINGS_PATH, "quality")
        self.assertEqual(result["state"]["preset"], "quality")
        # posix_rename пробовался (для бэкапа и цели), но упал → fallback
        self.assertIn((TMP_PATH, SETTINGS_PATH), fake.posix_rename_calls)
        # цель удалена через posix_remove (приоритетнее remove), затем rename
        self.assertEqual(fake.posix_remove_calls, [SETTINGS_PATH])
        self.assertNotIn(SETTINGS_PATH, fake.remove_calls)
        self.assertGreaterEqual(fake.plain_rename_calls.count((TMP_PATH, SETTINGS_PATH)), 2)
        self.assertIn("sg.ResolutionQuality=100.000000", _read_text(fake))
        self.assertIn("FrameRateLimit=0.000000", _read_text(fake))
        self.assertEqual(_read_file(fake, BACKUP_PATH), ORIGINAL_LF.encode("utf-8"))
        self.assertTrue(_no_tmp_files(fake))

    def test_full_replace_failure_cleans_tmp_and_keeps_original(self) -> None:
        fake = _NeverReplaceSFTP(SETTINGS_PATH)
        self._setup(fake)
        ssh = _GameSSH(fake)

        with self.assertRaises(GameSettingsError) as ctx:
            apply_ue_preset(ssh, SETTINGS_PATH, "performance")
        self.assertIn("Не удалось сохранить настройки", str(ctx.exception))
        # цель не удалось ни заменить, ни удалить — оригинал на месте
        self.assertEqual(_read_file(fake, SETTINGS_PATH), ORIGINAL_LF.encode("utf-8"))
        self.assertEqual(_read_file(fake, BACKUP_PATH), ORIGINAL_LF.encode("utf-8"))
        self.assertTrue(_no_tmp_files(fake))
        self.assertNotIn(TMP_PATH, fake.entries)
        # были попытки posix_rename и обычного rename
        self.assertIn((TMP_PATH, SETTINGS_PATH), fake.posix_rename_calls)
        self.assertGreaterEqual(fake.rename_attempts.count((TMP_PATH, SETTINGS_PATH)), 2)

    def test_full_replace_failure_without_posix_rename(self) -> None:
        fake = _NeverReplaceSFTP(SETTINGS_PATH, with_posix_rename=False)
        self._setup(fake)
        ssh = _GameSSH(fake)
        with self.assertRaises(GameSettingsError):
            apply_ue_preset(ssh, SETTINGS_PATH, "balanced")
        self.assertEqual(_read_file(fake, SETTINGS_PATH), ORIGINAL_LF.encode("utf-8"))
        self.assertTrue(_no_tmp_files(fake))
        self.assertNotIn(BACKUP_PATH + ".deckdeck.tmp", fake.entries)

    def test_sftp_errors_wrapped(self) -> None:
        ssh = _GameSSH(None)
        with self.assertRaises(GameSettingsError):
            ue_preset_state(ssh, SETTINGS_PATH)
        with self.assertRaises(GameSettingsError):
            restore_ue_settings(ssh, SETTINGS_PATH)


# ---------------------------------------------------------------------------
# preview_ue_preset / SettingsChange (предпросмотр «было → стало» без записи)
# ---------------------------------------------------------------------------

def _balanced_sample() -> str:
    """Реалистичный файл Hogwarts с текущими настройками пресета balanced."""
    out: list[str] = []
    for line in ORIGINAL_LF.splitlines():
        if line.startswith("sg.ResolutionQuality="):
            out.append("sg.ResolutionQuality=66.000000")
        elif any(line.startswith(key + "=") for key in QUALITY_KEYS):
            out.append(line.split("=", 1)[0] + "=1")
        elif any(line.startswith(key + "=") for key in RAYTRACING_KEYS):
            out.append(line.split("=", 1)[0] + "=0")
        elif line.startswith("bUseVSync="):
            out.append("bUseVSync=False")
        elif line.startswith("bUseDynamicResolution="):
            out.append("bUseDynamicResolution=False")
        elif line.startswith("FrameRateLimit="):
            out.append("FrameRateLimit=60.000000")
        else:
            out.append(line)
    return "\n".join(out) + "\n"


PREVIEW_KEY_ORDER = [
    "sg.ResolutionQuality",
    *QUALITY_KEYS,
    *RAYTRACING_KEYS,
    "bUseVSync",
    "bUseDynamicResolution",
    "FrameRateLimit",
]

PREVIEW_LABELS = {
    "sg.ResolutionQuality": "Масштаб разрешения",
    "sg.ViewDistanceQuality": "Дальность прорисовки",
    "sg.AntiAliasingQuality": "Сглаживание",
    "sg.ShadowQuality": "Тени",
    "sg.PostProcessQuality": "Постобработка",
    "sg.TextureQuality": "Текстуры",
    "sg.EffectsQuality": "Эффекты",
    "sg.FoliageQuality": "Растительность",
    "sg.ShadingQuality": "Освещение",
    "sg.VolumetricsQuality": "Объёмный свет и туман",
    "sg.SkyQuality": "Небо и облака",
    "sg.PopulationQuality": "Плотность NPC и транспорта",
    "sg.RaytracingQuality": "Трассировка лучей",
    "sg.RaytracingReflectionsQuality": "RT-отражения",
    "sg.RaytracingShadowsQuality": "RT-тени",
    "bUseVSync": "Вертикальная синхронизация",
    "bUseDynamicResolution": "Динамическое разрешение",
    "FrameRateLimit": "Лимит кадров",
}


class TestPreviewUePreset(unittest.TestCase):
    def _assert_no_writes(self, fake: FakeSFTP) -> None:
        self.assertTrue(
            all("w" not in h.mode and "+" not in h.mode for h in fake.open_handles),
            [h.mode for h in fake.open_handles],
        )
        self.assertEqual(fake.rename_calls, [])
        self.assertEqual(fake.removed, [])
        self.assertTrue(_no_tmp_files(fake))

    def test_settings_change_defaults(self) -> None:
        change = SettingsChange(
            key="sg.ShadowQuality", label="Тени", old="Среднее (1)", new="Высокое (2)"
        )
        self.assertTrue(change.changed)
        self.assertEqual(change.group, "graphics")
        engine = SettingsChange(
            key="FrameRateLimit", label="Лимит кадров", old="60 FPS", new="Без лимита",
            changed=False, group="engine",
        )
        self.assertFalse(engine.changed)
        self.assertEqual(engine.group, "engine")

    def test_preview_quality_on_balanced_sample(self) -> None:
        ssh, fake = _make_ssh(_balanced_sample())
        entries_before = set(fake.entries)
        data_before = dict(fake.files_data)

        result = preview_ue_preset(ssh, SETTINGS_PATH, "quality")

        self.assertEqual(result["preset"], "quality")
        self.assertEqual(result["changed_count"], 13)
        self.assertEqual(result["unchanged_count"], 5)
        self.assertFalse(result["running"])
        self.assertFalse(result["backup_exists"])
        changes = result["changes"]
        self.assertEqual(len(changes), 18)
        self.assertTrue(all(isinstance(c, SettingsChange) for c in changes))
        self.assertEqual([c.key for c in changes], PREVIEW_KEY_ORDER)
        self.assertEqual({c.key: c.label for c in changes}, PREVIEW_LABELS)
        by_key = {c.key: c for c in changes}

        res = by_key["sg.ResolutionQuality"]
        self.assertEqual((res.label, res.old, res.new), ("Масштаб разрешения", "66 %", "100 %"))
        self.assertTrue(res.changed)
        self.assertEqual(res.group, "graphics")

        shadow = by_key["sg.ShadowQuality"]
        self.assertEqual((shadow.label, shadow.old, shadow.new), ("Тени", "Среднее (1)", "Высокое (2)"))
        self.assertTrue(shadow.changed)
        self.assertEqual(shadow.group, "graphics")
        for key in QUALITY_KEYS:
            item = by_key[key]
            self.assertEqual(item.old, "Среднее (1)", key)
            self.assertEqual(item.new, "Высокое (2)", key)
            self.assertTrue(item.changed, key)
            self.assertEqual(item.group, "graphics", key)

        for key in RAYTRACING_KEYS:
            item = by_key[key]
            self.assertEqual((item.old, item.new), ("Выкл (0)", "Выкл (0)"), key)
            self.assertFalse(item.changed, key)
            self.assertEqual(item.group, "graphics", key)

        vsync = by_key["bUseVSync"]
        self.assertEqual((vsync.label, vsync.old, vsync.new), ("Вертикальная синхронизация", "Выкл", "Выкл"))
        self.assertFalse(vsync.changed)
        self.assertEqual(vsync.group, "engine")
        dyn = by_key["bUseDynamicResolution"]
        self.assertEqual((dyn.label, dyn.old, dyn.new), ("Динамическое разрешение", "Выкл", "Выкл"))
        self.assertFalse(dyn.changed)
        self.assertEqual(dyn.group, "engine")

        limit = by_key["FrameRateLimit"]
        self.assertEqual((limit.label, limit.old, limit.new), ("Лимит кадров", "60 FPS", "Без лимита"))
        self.assertTrue(limit.changed)
        self.assertEqual(limit.group, "engine")

        self.assertEqual(sum(1 for c in changes if c.changed), 13)
        self.assertEqual(sum(1 for c in changes if not c.changed), 5)

        # ничего не записано: ни файл, ни бэкап, ни tmp; только чтение
        self._assert_no_writes(fake)
        self.assertEqual(set(fake.entries), entries_before)
        self.assertEqual(fake.files_data, data_before)
        self.assertNotIn(BACKUP_PATH, fake.entries)
        self.assertEqual(_read_file(fake, SETTINGS_PATH), _balanced_sample().encode("utf-8"))

    def test_preview_same_preset_no_changes_and_other_preset(self) -> None:
        ssh, fake = _make_ssh(_balanced_sample())
        same = preview_ue_preset(ssh, SETTINGS_PATH, "balanced")
        self.assertEqual(same["preset"], "balanced")
        self.assertEqual(same["changed_count"], 0)
        self.assertEqual(same["unchanged_count"], 18)
        self.assertTrue(all(not c.changed and c.old == c.new for c in same["changes"]))
        by_key = {c.key: c for c in same["changes"]}
        self.assertEqual((by_key["sg.ResolutionQuality"].old, by_key["sg.ResolutionQuality"].new), ("66 %", "66 %"))
        self.assertEqual(by_key["sg.ShadowQuality"].old, "Среднее (1)")
        self.assertEqual(by_key["FrameRateLimit"].old, "60 FPS")
        self.assertEqual(by_key["sg.RaytracingQuality"].old, "Выкл (0)")
        self.assertTrue(all(c.group == ("engine" if c.key in ("bUseVSync", "bUseDynamicResolution", "FrameRateLimit") else "graphics") for c in same["changes"]))
        self._assert_no_writes(fake)

        perf = preview_ue_preset(ssh, SETTINGS_PATH, "performance")
        self.assertEqual(perf["preset"], "performance")
        self.assertEqual(perf["changed_count"], 13)
        self.assertEqual(perf["unchanged_count"], 5)
        p = {c.key: c for c in perf["changes"]}
        self.assertEqual((p["sg.ResolutionQuality"].old, p["sg.ResolutionQuality"].new), ("66 %", "50 %"))
        self.assertEqual((p["sg.ShadowQuality"].old, p["sg.ShadowQuality"].new), ("Среднее (1)", "Низкое (0)"))
        self.assertEqual((p["FrameRateLimit"].old, p["FrameRateLimit"].new), ("60 FPS", "40 FPS"))
        self.assertFalse(p["sg.RaytracingQuality"].changed)
        self.assertFalse(p["bUseVSync"].changed)
        self._assert_no_writes(fake)

    def test_preview_missing_keys_old_not_set(self) -> None:
        # файл без ключей пресета → все old «не задано», changed=True
        ssh, fake = _make_ssh("[/Script/Engine.GameUserSettings]\nResolutionSizeX=1280\n")
        result = preview_ue_preset(ssh, SETTINGS_PATH, "balanced")
        self.assertEqual(result["changed_count"], 18)
        self.assertEqual(result["unchanged_count"], 0)
        self.assertTrue(all(c.old == "не задано" and c.changed for c in result["changes"]))
        by_key = {c.key: c for c in result["changes"]}
        self.assertEqual(by_key["sg.ResolutionQuality"].new, "66 %")
        self.assertEqual(by_key["sg.ShadowQuality"].new, "Среднее (1)")
        self.assertEqual(by_key["sg.RaytracingQuality"].new, "Выкл (0)")
        self.assertEqual(by_key["bUseVSync"].new, "Выкл")
        self.assertEqual(by_key["bUseDynamicResolution"].new, "Выкл")
        self.assertEqual(by_key["FrameRateLimit"].new, "60 FPS")
        self.assertNotIn(BACKUP_PATH, fake.entries)
        self._assert_no_writes(fake)

        # частично заполненный файл: совпадающие ключи changed=False
        partial = (
            "[ScalabilityGroups]\n"
            "sg.ResolutionQuality=66.000000\n"
            "\n"
            "[/Script/Engine.GameUserSettings]\n"
            "FrameRateLimit=60.000000\n"
        )
        ssh2, fake2 = _make_ssh(partial)
        res2 = preview_ue_preset(ssh2, SETTINGS_PATH, "balanced")
        self.assertEqual(res2["changed_count"], 16)
        self.assertEqual(res2["unchanged_count"], 2)
        p2 = {c.key: c for c in res2["changes"]}
        self.assertFalse(p2["sg.ResolutionQuality"].changed)
        self.assertEqual((p2["sg.ResolutionQuality"].old, p2["sg.ResolutionQuality"].new), ("66 %", "66 %"))
        self.assertFalse(p2["FrameRateLimit"].changed)
        self.assertEqual(p2["FrameRateLimit"].old, "60 FPS")
        self.assertTrue(p2["sg.ShadowQuality"].changed)
        self.assertEqual(p2["sg.ShadowQuality"].old, "не задано")
        self.assertTrue(p2["bUseVSync"].changed)
        self.assertEqual(p2["bUseVSync"].old, "не задано")
        self._assert_no_writes(fake2)

    def test_preview_backup_exists_true_false_and_not_created(self) -> None:
        ssh, fake = _make_ssh(_balanced_sample())
        first = preview_ue_preset(ssh, SETTINGS_PATH, "quality")
        self.assertFalse(first["backup_exists"])
        self.assertNotIn(BACKUP_PATH, fake.entries)  # preview не создаёт бэкап

        _ensure_dirs(fake, BACKUP_PATH)
        fake.add_file(BACKUP_PATH, b"original backup")
        second = preview_ue_preset(ssh, SETTINGS_PATH, "quality")
        self.assertTrue(second["backup_exists"])
        self.assertEqual(second["changed_count"], 13)
        # бэкап и файл не изменены
        self.assertEqual(_read_file(fake, BACKUP_PATH), b"original backup")
        self.assertEqual(_read_file(fake, SETTINGS_PATH), _balanced_sample().encode("utf-8"))
        self._assert_no_writes(fake)

    def test_preview_running_flag_no_exception(self) -> None:
        # запущенная игра: running=True, исключения нет, изменения считаются
        ssh, fake = _make_ssh(_balanced_sample(), running=True)
        result = preview_ue_preset(ssh, SETTINGS_PATH, "quality", appid="990080")
        self.assertTrue(result["running"])
        self.assertEqual(result["changed_count"], 13)
        self.assertEqual(len(ssh.exec_calls), 1)
        self.assertEqual(ssh.commands[0], "pgrep -f '[c]ompatdata/990080/' >/dev/null 2>&1")
        self._assert_no_writes(fake)

        # check_running=False → running=False и pgrep не вызывается
        ssh2, fake2 = _make_ssh(_balanced_sample(), running=True)
        result2 = preview_ue_preset(
            ssh2, SETTINGS_PATH, "quality", appid="990080", check_running=False
        )
        self.assertFalse(result2["running"])
        self.assertEqual(ssh2.exec_calls, [])
        self._assert_no_writes(fake2)

        # без appid → running=False и pgrep не вызывается
        ssh3, fake3 = _make_ssh(_balanced_sample(), running=True)
        result3 = preview_ue_preset(ssh3, SETTINGS_PATH, "quality")
        self.assertFalse(result3["running"])
        self.assertEqual(ssh3.exec_calls, [])
        self._assert_no_writes(fake3)

        # ошибка проверки pgrep не роняет preview → running=False
        ssh4, fake4 = _make_ssh(_balanced_sample(), running=True)
        ssh4.exec_error = RuntimeError("pgrep failed")
        result4 = preview_ue_preset(ssh4, SETTINGS_PATH, "quality", appid="990080")
        self.assertFalse(result4["running"])
        self.assertEqual(result4["changed_count"], 13)
        self._assert_no_writes(fake4)

    def test_preview_writes_nothing_for_all_presets(self) -> None:
        for preset_id in ("performance", "balanced", "quality"):
            with self.subTest(preset=preset_id):
                ssh, fake = _make_ssh(ORIGINAL_LF)
                before_entries = set(fake.entries)
                before_data = dict(fake.files_data)
                result = preview_ue_preset(ssh, SETTINGS_PATH, preset_id)
                self.assertEqual(result["preset"], preset_id)
                self.assertGreater(result["changed_count"], 0)
                self._assert_no_writes(fake)
                self.assertEqual(set(fake.entries), before_entries)
                self.assertEqual(fake.files_data, before_data)
                self.assertNotIn(BACKUP_PATH, fake.entries)

    def test_preview_value_formatting_variants(self) -> None:
        original = (
            "[ScalabilityGroups]\n"
            "sg.ResolutionQuality=75.5\n"
            "sg.ShadowQuality=3\n"
            "sg.RaytracingQuality=2\n"
            "sg.RaytracingReflectionsQuality=1\n"
            "[/Script/Engine.GameUserSettings]\n"
            "bUseVSync=True\n"
            "bUseDynamicResolution=1\n"
            "FrameRateLimit=30.5\n"
        )
        ssh, _fake = _make_ssh(original)
        result = preview_ue_preset(ssh, SETTINGS_PATH, "balanced")
        by_key = {c.key: c for c in result["changes"]}
        self.assertEqual((by_key["sg.ResolutionQuality"].old, by_key["sg.ResolutionQuality"].new), ("75.5 %", "66 %"))
        self.assertEqual((by_key["sg.ShadowQuality"].old, by_key["sg.ShadowQuality"].new), ("3", "Среднее (1)"))
        self.assertEqual((by_key["sg.ViewDistanceQuality"].old, by_key["sg.ViewDistanceQuality"].new), ("не задано", "Среднее (1)"))
        self.assertEqual((by_key["sg.RaytracingQuality"].old, by_key["sg.RaytracingQuality"].new), ("Вкл (2)", "Выкл (0)"))
        self.assertEqual((by_key["sg.RaytracingReflectionsQuality"].old, by_key["sg.RaytracingReflectionsQuality"].new), ("Вкл (1)", "Выкл (0)"))
        self.assertEqual((by_key["sg.RaytracingShadowsQuality"].old, by_key["sg.RaytracingShadowsQuality"].new), ("не задано", "Выкл (0)"))
        self.assertEqual((by_key["bUseVSync"].old, by_key["bUseVSync"].new), ("Вкл", "Выкл"))
        self.assertEqual((by_key["bUseDynamicResolution"].old, by_key["bUseDynamicResolution"].new), ("Вкл", "Выкл"))
        self.assertEqual((by_key["FrameRateLimit"].old, by_key["FrameRateLimit"].new), ("30.5 FPS", "60 FPS"))
        self.assertTrue(all(c.changed for c in result["changes"]))

        # 0.0 FPS → «Без лимита»; 66.0 семантически равно 66.000000
        original2 = (
            "[ScalabilityGroups]\n"
            "sg.ResolutionQuality=66.0\n"
            "[/Script/Engine.GameUserSettings]\n"
            "FrameRateLimit=0.000000\n"
        )
        ssh2, _fake2 = _make_ssh(original2)
        res2 = preview_ue_preset(ssh2, SETTINGS_PATH, "balanced")
        b2 = {c.key: c for c in res2["changes"]}
        self.assertEqual((b2["FrameRateLimit"].old, b2["FrameRateLimit"].new), ("Без лимита", "60 FPS"))
        self.assertTrue(b2["FrameRateLimit"].changed)
        self.assertEqual((b2["sg.ResolutionQuality"].old, b2["sg.ResolutionQuality"].new), ("66 %", "66 %"))
        self.assertFalse(b2["sg.ResolutionQuality"].changed)
        self.assertEqual(res2["changed_count"], 17)
        self.assertEqual(res2["unchanged_count"], 1)

    def test_preview_invalid_path_preset_and_missing_file(self) -> None:
        for bad in (
            "",
            "relative/compatdata/990080/GameUserSettings.ini",
            "/home/deck/GameUserSettings.ini",
            "/home/deck/steamapps/compatdata/990080/pfx/Other.ini",
            "/home/deck/steamapps/compatdata/../compatdata/990080/GameUserSettings.ini",
            None,
        ):
            with self.subTest(path=bad):
                ssh, fake = _make_ssh(_balanced_sample())
                with self.assertRaises(GameSettingsError):
                    preview_ue_preset(ssh, bad, "balanced", appid="990080")  # type: ignore[arg-type]
                self.assertEqual(ssh.exec_calls, [])
                self.assertEqual(ssh.sftp_calls, 0)
                self.assertEqual(_read_file(fake, SETTINGS_PATH), _balanced_sample().encode("utf-8"))
                self.assertEqual(fake.rename_calls, [])

        for bad_preset in ("ultra", "", None, "low", 1):
            with self.subTest(preset=bad_preset):
                ssh, fake = _make_ssh(_balanced_sample())
                with self.assertRaises(GameSettingsError):
                    preview_ue_preset(ssh, SETTINGS_PATH, bad_preset)  # type: ignore[arg-type]
                self.assertEqual(ssh.exec_calls, [])
                self.assertEqual(ssh.sftp_calls, 0)
                self.assertNotIn(BACKUP_PATH, fake.entries)

        # файла нет → GameSettingsError, ничего не пишется
        fake = FakeSFTP()
        _ensure_dirs(fake, SETTINGS_PATH)
        ssh = _GameSSH(fake)
        with self.assertRaises(GameSettingsError) as ctx:
            preview_ue_preset(ssh, SETTINGS_PATH, "balanced")
        self.assertIn("не найден", str(ctx.exception).lower())
        self.assertNotIn(BACKUP_PATH, fake.entries)
        self.assertEqual(fake.rename_calls, [])


# ---------------------------------------------------------------------------
# Произвольные значения: normalize_ue_values / preview_ue_values / apply_ue_values
# ---------------------------------------------------------------------------

def _community_values() -> dict[str, str]:
    """Полный набор 18 ключей: уровень 2 (High), 100 %, лимит 40 FPS, RT выкл."""
    values: dict[str, str] = {"sg.ResolutionQuality": "100"}
    for key in QUALITY_KEYS:
        values[key] = "2"
    for key in RAYTRACING_KEYS:
        values[key] = "0"
    values["bUseVSync"] = "False"
    values["bUseDynamicResolution"] = "False"
    values["FrameRateLimit"] = "40"
    return values


class TestArbitraryUeValues(unittest.TestCase):
    def _assert_no_writes(self, fake: FakeSFTP) -> None:
        self.assertTrue(
            all("w" not in h.mode and "+" not in h.mode for h in fake.open_handles),
            [h.mode for h in fake.open_handles],
        )
        self.assertEqual(fake.rename_calls, [])
        self.assertEqual(fake.removed, [])
        self.assertTrue(_no_tmp_files(fake))

    def test_normalize_ue_values_canonical_and_order(self) -> None:
        raw = {
            "FrameRateLimit": "60",
            "bUseVSync": "false",
            "sg.ShadowQuality": "2",
            "sg.ResolutionQuality": "66.0",
            "bUseDynamicResolution": 0,
            "sg.RaytracingQuality": 1,
        }
        norm = normalize_ue_values(raw)  # type: ignore[arg-type]
        self.assertEqual(
            list(norm.keys()),
            [
                "sg.ResolutionQuality",
                "sg.ShadowQuality",
                "sg.RaytracingQuality",
                "bUseVSync",
                "bUseDynamicResolution",
                "FrameRateLimit",
            ],
        )
        self.assertEqual(
            norm,
            {
                "sg.ResolutionQuality": "66.000000",
                "sg.ShadowQuality": "2",
                "sg.RaytracingQuality": "1",
                "bUseVSync": "False",
                "bUseDynamicResolution": "False",
                "FrameRateLimit": "60.000000",
            },
        )
        # пустой набор → {}; только переданные ключи; порядок _ALL_STATE_KEYS
        self.assertEqual(normalize_ue_values({}), {})
        subset = normalize_ue_values(
            {"FrameRateLimit": "0", "sg.ResolutionQuality": "100.0"}
        )
        self.assertEqual(list(subset), ["sg.ResolutionQuality", "FrameRateLimit"])
        self.assertEqual(subset["FrameRateLimit"], "0.000000")

        # bool-варианты
        for raw_bool, expected in (
            (True, "True"), ("True", "True"), ("true", "True"), ("1", "True"),
            (1, "True"), (False, "False"), ("False", "False"), ("false", "False"),
            ("0", "False"), (0, "False"),
        ):
            with self.subTest(raw_bool=raw_bool):
                self.assertEqual(normalize_ue_values({"bUseVSync": raw_bool})["bUseVSync"], expected)  # type: ignore[dict-item]

        # границы диапазонов и целые
        self.assertEqual(normalize_ue_values({"sg.ResolutionQuality": "25"})["sg.ResolutionQuality"], "25.000000")
        self.assertEqual(normalize_ue_values({"sg.ResolutionQuality": "200"})["sg.ResolutionQuality"], "200.000000")
        self.assertEqual(normalize_ue_values({"FrameRateLimit": "0"})["FrameRateLimit"], "0.000000")
        self.assertEqual(normalize_ue_values({"FrameRateLimit": "1000"})["FrameRateLimit"], "1000.000000")
        for key in QUALITY_KEYS + RAYTRACING_KEYS:
            self.assertEqual(normalize_ue_values({key: "4"})[key], "4")
            self.assertEqual(normalize_ue_values({key: "2.0"})[key], "2")
            self.assertEqual(normalize_ue_values({key: 0})[key], "0")  # type: ignore[dict-item]

    def test_normalize_ue_values_errors(self) -> None:
        # неизвестный ключ
        for bad_values in (
            {"sg.UnknownQuality": "1"},
            {"ResolutionSizeX": "1280"},
            {"sg.ResolutionQuality": "50", "FrameRateLimit": "60", "foo": "bar"},
            {123: "1"},
        ):
            with self.subTest(values=bad_values):
                with self.assertRaises(GameSettingsError):
                    normalize_ue_values(bad_values)  # type: ignore[arg-type]
        for bad_container in (None, [], "x", 5):
            with self.subTest(container=bad_container):
                with self.assertRaises(GameSettingsError):
                    normalize_ue_values(bad_container)  # type: ignore[arg-type]

        # битые/вне диапазона значения
        bad_cases = [
            ("sg.ResolutionQuality", "24.9"),
            ("sg.ResolutionQuality", "200.1"),
            ("sg.ResolutionQuality", "nan"),
            ("sg.ResolutionQuality", "inf"),
            ("sg.ResolutionQuality", "abc"),
            ("sg.ResolutionQuality", ""),
            ("sg.ResolutionQuality", True),
            ("sg.ResolutionQuality", -50),
            ("FrameRateLimit", "-0.1"),
            ("FrameRateLimit", "1000.1"),
            ("FrameRateLimit", "nan"),
            ("FrameRateLimit", "abc"),
            ("FrameRateLimit", ""),
            ("FrameRateLimit", False),
            ("bUseVSync", "maybe"),
            ("bUseVSync", "2"),
            ("bUseVSync", ""),
            ("bUseVSync", None),
            ("bUseDynamicResolution", "yes"),
            ("bUseDynamicResolution", 2),
        ]
        for key, value in bad_cases:
            with self.subTest(key=key, value=value):
                with self.assertRaises(GameSettingsError):
                    normalize_ue_values({key: value})  # type: ignore[dict-item]
        for key in ("sg.ShadowQuality", "sg.RaytracingQuality", "sg.ResolutionQuality"):
            for bad in ("5", "-1", "1.5", "abc", "", None, True):
                with self.subTest(key=key, bad=bad):
                    with self.assertRaises(GameSettingsError):
                        normalize_ue_values({key: bad})  # type: ignore[dict-item]

    def test_apply_values_text_generic_and_wrapper(self) -> None:
        # _apply_preset_text — обёртка над _apply_values_text
        text = ORIGINAL_LF
        self.assertEqual(
            _apply_preset_text(text, "balanced"),
            _apply_values_text(text, _expected_values("balanced")),
        )
        # произвольный набор: только переданные ключи, секции создаются при отсутствии
        expected = _values_expected(
            {"sg.ShadowQuality": "2", "FrameRateLimit": "40", "bUseVSync": "True"}
        )
        new_text, changed = _apply_values_text(
            "[Branding]\nBrandingImage=None\n", expected
        )
        self.assertEqual(
            list(changed), ["sg.ShadowQuality", "bUseVSync", "FrameRateLimit"]
        )
        self.assertIn("[ScalabilityGroups]\nsg.ShadowQuality=2\n", new_text)
        self.assertIn(
            "[/Script/Engine.GameUserSettings]\nbUseVSync=True\nFrameRateLimit=40.000000",
            new_text,
        )
        self.assertNotIn("sg.ResolutionQuality", new_text)
        self.assertNotIn("bUseDynamicResolution", new_text)
        # путь _values_expected нормализует значения
        self.assertEqual(
            expected,
            {
                "sg.ShadowQuality": ("2", "ScalabilityGroups"),
                "bUseVSync": ("True", "/Script/Engine.GameUserSettings"),
                "FrameRateLimit": ("40.000000", "/Script/Engine.GameUserSettings"),
            },
        )

    def test_preview_ue_values_full_set(self) -> None:
        ssh, fake = _make_ssh(_balanced_sample())
        entries_before = set(fake.entries)
        data_before = dict(fake.files_data)

        result = preview_ue_values(ssh, SETTINGS_PATH, _community_values())

        self.assertEqual(result["preset"], "custom")
        self.assertEqual(result["changed_count"], 13)
        self.assertEqual(result["unchanged_count"], 5)
        self.assertFalse(result["running"])
        self.assertFalse(result["backup_exists"])
        changes = result["changes"]
        self.assertEqual([c.key for c in changes], PREVIEW_KEY_ORDER)
        by_key = {c.key: c for c in changes}

        res = by_key["sg.ResolutionQuality"]
        self.assertEqual((res.label, res.old, res.new), ("Масштаб разрешения", "66 %", "100 %"))
        self.assertTrue(res.changed)
        shadow = by_key["sg.ShadowQuality"]
        self.assertEqual((shadow.label, shadow.old, shadow.new), ("Тени", "Среднее (1)", "Высокое (2)"))
        self.assertTrue(shadow.changed)
        for key in QUALITY_KEYS:
            self.assertEqual(by_key[key].old, "Среднее (1)", key)
            self.assertEqual(by_key[key].new, "Высокое (2)", key)
            self.assertTrue(by_key[key].changed, key)
        for key in RAYTRACING_KEYS:
            self.assertEqual((by_key[key].old, by_key[key].new), ("Выкл (0)", "Выкл (0)"), key)
            self.assertFalse(by_key[key].changed, key)
        self.assertEqual((by_key["bUseVSync"].old, by_key["bUseVSync"].new), ("Выкл", "Выкл"))
        self.assertFalse(by_key["bUseVSync"].changed)
        self.assertEqual((by_key["bUseDynamicResolution"].old, by_key["bUseDynamicResolution"].new), ("Выкл", "Выкл"))
        self.assertFalse(by_key["bUseDynamicResolution"].changed)
        self.assertEqual((by_key["FrameRateLimit"].old, by_key["FrameRateLimit"].new), ("60 FPS", "40 FPS"))
        self.assertTrue(by_key["FrameRateLimit"].changed)
        self.assertEqual(by_key["FrameRateLimit"].group, "engine")

        # ничего не записано
        self._assert_no_writes(fake)
        self.assertEqual(set(fake.entries), entries_before)
        self.assertEqual(fake.files_data, data_before)
        self.assertNotIn(BACKUP_PATH, fake.entries)

    def test_preview_ue_values_rt_enabled_and_subset(self) -> None:
        ssh, fake = _make_ssh(_balanced_sample())
        # RT включён (уровень 4 → Вкл (n)) + произвольный subset
        rt_values = dict(_community_values())
        for key in RAYTRACING_KEYS:
            rt_values[key] = "4"
        res_rt = preview_ue_values(ssh, SETTINGS_PATH, rt_values)
        by_key = {c.key: c for c in res_rt["changes"]}
        self.assertEqual((by_key["sg.RaytracingQuality"].old, by_key["sg.RaytracingQuality"].new), ("Выкл (0)", "Вкл (4)"))
        self.assertTrue(by_key["sg.RaytracingQuality"].changed)
        self.assertEqual(res_rt["changed_count"], 16)
        self.assertEqual(res_rt["unchanged_count"], 2)  # bUseVSync и bUseDynamicResolution
        self.assertEqual([c.key for c in res_rt["changes"]], PREVIEW_KEY_ORDER)

        # подмножество: только 2 ключа, порядок _ALL_STATE_KEYS
        sub = preview_ue_values(
            ssh,
            SETTINGS_PATH,
            {"FrameRateLimit": "40", "sg.ShadowQuality": "2", "bUseVSync": True},
        )
        self.assertEqual(sub["preset"], "custom")
        self.assertEqual([c.key for c in sub["changes"]], ["sg.ShadowQuality", "bUseVSync", "FrameRateLimit"])
        self.assertEqual(sub["changed_count"], 3)  # Shadow 1→2, VSync False→True, Limit 60→40
        self.assertEqual(sub["unchanged_count"], 0)
        sb = {c.key: c for c in sub["changes"]}
        self.assertEqual((sb["sg.ShadowQuality"].old, sb["sg.ShadowQuality"].new), ("Среднее (1)", "Высокое (2)"))
        self.assertEqual((sb["bUseVSync"].old, sb["bUseVSync"].new), ("Выкл", "Вкл"))
        self.assertTrue(sb["bUseVSync"].changed)
        self.assertEqual((sb["FrameRateLimit"].old, sb["FrameRateLimit"].new), ("60 FPS", "40 FPS"))
        self.assertTrue(sb["FrameRateLimit"].changed)
        self._assert_no_writes(fake)

        # отсутствующие ключи → «не задано», changed=True
        ssh2, fake2 = _make_ssh("[Branding]\nBrandingImage=None\n")
        missing = preview_ue_values(
            ssh2, SETTINGS_PATH, {"sg.ShadowQuality": "2", "FrameRateLimit": "40"}
        )
        mb = {c.key: c for c in missing["changes"]}
        self.assertTrue(all(c.changed and c.old == "не задано" for c in missing["changes"]))
        self.assertEqual((mb["sg.ShadowQuality"].new, mb["FrameRateLimit"].new), ("Высокое (2)", "40 FPS"))
        self.assertNotIn(BACKUP_PATH, fake2.entries)
        self._assert_no_writes(fake2)

    def test_preview_ue_values_running_backup_and_validation(self) -> None:
        ssh, fake = _make_ssh(_balanced_sample(), running=True)
        res = preview_ue_values(
            ssh, SETTINGS_PATH, {"sg.ShadowQuality": "2"}, appid="990080"
        )
        self.assertTrue(res["running"])
        self.assertEqual(len(ssh.exec_calls), 1)
        self.assertIn("[c]ompatdata/990080/", ssh.commands[0])
        self._assert_no_writes(fake)

        ssh2, _ = _make_ssh(_balanced_sample(), running=True)
        res2 = preview_ue_values(
            ssh2, SETTINGS_PATH, {"sg.ShadowQuality": "2"}, appid="990080", check_running=False
        )
        self.assertFalse(res2["running"])
        self.assertEqual(ssh2.exec_calls, [])

        # backup_exists
        ssh3, fake3 = _make_ssh(_balanced_sample())
        self.assertFalse(preview_ue_values(ssh3, SETTINGS_PATH, {"sg.ShadowQuality": "2"})["backup_exists"])
        _ensure_dirs(fake3, BACKUP_PATH)
        fake3.add_file(BACKUP_PATH, b"bak")
        self.assertTrue(preview_ue_values(ssh3, SETTINGS_PATH, {"sg.ShadowQuality": "2"})["backup_exists"])

        # невалидные значения/путь → GameSettingsError без обращения к Deck
        for bad_values in (
            {"sg.UnknownQuality": "1"},
            {"sg.ShadowQuality": "9"},
            {"sg.ResolutionQuality": "10"},
            {"FrameRateLimit": "abc"},
            {"bUseVSync": "maybe"},
            None,
        ):
            with self.subTest(bad_values=bad_values):
                ssh4, fake4 = _make_ssh(_balanced_sample(), running=True)
                with self.assertRaises(GameSettingsError):
                    preview_ue_values(ssh4, SETTINGS_PATH, bad_values, appid="990080")  # type: ignore[arg-type]
                self.assertEqual(ssh4.exec_calls, [])
                self.assertEqual(ssh4.sftp_calls, 0)
                self.assertNotIn(BACKUP_PATH, fake4.entries)
        for bad_path in ("", "relative/compatdata/1/GameUserSettings.ini", "/home/deck/GameUserSettings.ini", None):
            with self.subTest(bad_path=bad_path):
                ssh5, _ = _make_ssh(_balanced_sample())
                with self.assertRaises(GameSettingsError):
                    preview_ue_values(ssh5, bad_path, {"sg.ShadowQuality": "2"})  # type: ignore[arg-type]
                self.assertEqual(ssh5.sftp_calls, 0)

    def test_apply_ue_values_full_set(self) -> None:
        ssh, fake = _make_ssh(ORIGINAL_LF)
        result = apply_ue_values(ssh, SETTINGS_PATH, _community_values())

        self.assertEqual(result["preset"], "custom")
        self.assertEqual(result["backup"], BACKUP_PATH)
        self.assertEqual(_read_file(fake, BACKUP_PATH), ORIGINAL_LF.encode("utf-8"))
        changed = result["changed"]
        self.assertEqual(
            set(changed),
            {
                "sg.ResolutionQuality",
                "sg.ShadowQuality",
                "sg.EffectsQuality",
                "sg.FoliageQuality",
                "sg.ShadingQuality",
                "sg.VolumetricsQuality",
                "sg.PopulationQuality",
                "sg.RaytracingQuality",
                "FrameRateLimit",
            },
        )
        self.assertEqual(changed["sg.ResolutionQuality"], ["66.000000", "100.000000"])
        self.assertEqual(changed["sg.ShadowQuality"], ["1", "2"])
        self.assertEqual(changed["sg.RaytracingQuality"], ["1", "0"])
        self.assertEqual(changed["FrameRateLimit"], ["120.000000", "40.000000"])
        self.assertNotIn("sg.ViewDistanceQuality", changed)  # уже 2
        self.assertNotIn("bUseVSync", changed)  # уже False

        text = _read_text(fake)
        values = _ini_values(text)
        self.assertEqual(values["sg.ResolutionQuality"], "100.000000")
        for key in QUALITY_KEYS:
            self.assertEqual(values[key], "2", key)
        for key in RAYTRACING_KEYS:
            self.assertEqual(values[key], "0", key)
        self.assertEqual(values["bUseVSync"], "False")
        self.assertEqual(values["bUseDynamicResolution"], "False")
        self.assertEqual(values["FrameRateLimit"], "40.000000")
        # прочие строки сохранены
        self.assertIn("ResolutionSizeX=1280", text)
        self.assertIn("r.CustomLine=keep me", text)
        self.assertIn("; player comment line", text)
        # state: все качества 2 + разрешение 100 → quality
        self.assertEqual(result["state"]["preset"], "quality")
        self.assertTrue(result["state"]["has_backup"])
        self.assertEqual(result["state"]["values"]["FrameRateLimit"], 40.0)
        self.assertTrue(_no_tmp_files(fake))

        # идемпотентность: повтор с теми же значениями → changed пуст
        file_after = _read_file(fake, SETTINGS_PATH)
        backup_after = _read_file(fake, BACKUP_PATH)
        again = apply_ue_values(ssh, SETTINGS_PATH, _community_values())
        self.assertEqual(again["changed"], {})
        self.assertEqual(again["preset"], "custom")
        self.assertEqual(_read_file(fake, SETTINGS_PATH), file_after)
        self.assertEqual(_read_file(fake, BACKUP_PATH), backup_after)

    def test_apply_ue_values_subset_changes_only_given_keys(self) -> None:
        ssh, fake = _make_ssh(ORIGINAL_LF)
        subset = {"sg.ShadowQuality": "2", "FrameRateLimit": "40"}
        result = apply_ue_values(ssh, SETTINGS_PATH, subset)
        self.assertEqual(result["preset"], "custom")
        self.assertEqual(set(result["changed"]), {"sg.ShadowQuality", "FrameRateLimit"})
        self.assertEqual(result["changed"]["sg.ShadowQuality"], ["1", "2"])
        self.assertEqual(result["changed"]["FrameRateLimit"], ["120.000000", "40.000000"])
        text = _read_text(fake)
        values = _ini_values(text)
        self.assertEqual(values["sg.ShadowQuality"], "2")
        self.assertEqual(values["FrameRateLimit"], "40.000000")
        # остальные ключи не тронуты
        self.assertEqual(values["sg.ResolutionQuality"], "66.000000")
        self.assertEqual(values["sg.ViewDistanceQuality"], "2")
        self.assertEqual(values["sg.EffectsQuality"], "1")
        self.assertEqual(values["sg.RaytracingQuality"], "1")
        self.assertEqual(values["bUseVSync"], "False")
        self.assertEqual(_read_file(fake, BACKUP_PATH), ORIGINAL_LF.encode("utf-8"))
        self.assertTrue(result["state"]["has_backup"])
        self.assertEqual(result["state"]["values"]["sg.ShadowQuality"], 2)
        self.assertEqual(result["state"]["values"]["FrameRateLimit"], 40.0)
        self.assertTrue(_no_tmp_files(fake))

    def test_apply_ue_values_running_and_invalid(self) -> None:
        # запущенная игра → GameSettingsError, файл/бэкап не тронуты
        ssh, fake = _make_ssh(ORIGINAL_LF, running=True)
        with self.assertRaises(GameSettingsError) as ctx:
            apply_ue_values(ssh, SETTINGS_PATH, {"sg.ShadowQuality": "2"}, appid="990080")
        self.assertIn("Игра запущена", str(ctx.exception))
        self.assertEqual(_read_file(fake, SETTINGS_PATH), ORIGINAL_LF.encode("utf-8"))
        self.assertNotIn(BACKUP_PATH, fake.entries)
        self.assertEqual(ssh.sftp_calls, 0)
        self.assertEqual(len(ssh.exec_calls), 1)
        self.assertIn("[c]ompatdata/990080/", ssh.commands[0])

        # check_running=False → применяется
        ssh2, fake2 = _make_ssh(ORIGINAL_LF, running=True)
        res = apply_ue_values(
            ssh2, SETTINGS_PATH, {"sg.ShadowQuality": "2"}, appid="990080", check_running=False
        )
        self.assertEqual(res["changed"], {"sg.ShadowQuality": ["1", "2"]})
        self.assertEqual(ssh2.exec_calls, [])
        self.assertEqual(_ini_values(_read_text(fake2))["sg.ShadowQuality"], "2")

        # невалидные значения/путь → GameSettingsError до любых вызовов SSH/SFTP
        for bad_values in (
            {"sg.UnknownQuality": "1"},
            {"sg.ShadowQuality": "9"},
            {"sg.ResolutionQuality": "10"},
            {"FrameRateLimit": "-1"},
            {"bUseVSync": "maybe"},
            {"sg.ShadowQuality": "abc"},
        ):
            with self.subTest(bad_values=bad_values):
                ssh3, fake3 = _make_ssh(ORIGINAL_LF, running=True)
                with self.assertRaises(GameSettingsError):
                    apply_ue_values(ssh3, SETTINGS_PATH, bad_values, appid="990080")
                self.assertEqual(ssh3.exec_calls, [])
                self.assertEqual(ssh3.sftp_calls, 0)
                self.assertEqual(_read_file(fake3, SETTINGS_PATH), ORIGINAL_LF.encode("utf-8"))
                self.assertNotIn(BACKUP_PATH, fake3.entries)
        ssh4, _ = _make_ssh(ORIGINAL_LF)
        with self.assertRaises(GameSettingsError):
            apply_ue_values(ssh4, "/home/deck/GameUserSettings.ini", {"sg.ShadowQuality": "2"})
        self.assertEqual(ssh4.exec_calls, [])

    def test_apply_ue_values_write_failure_rolls_back(self) -> None:
        fake = _FlakyReplaceSFTP(SETTINGS_PATH, failures=2)
        _ensure_dirs(fake, SETTINGS_PATH)
        fake.add_file(SETTINGS_PATH, ORIGINAL_LF.encode("utf-8"))
        ssh = _GameSSH(fake)
        with self.assertRaises(GameSettingsError) as ctx:
            apply_ue_values(
                ssh,
                SETTINGS_PATH,
                {"sg.ResolutionQuality": "100", "sg.ShadowQuality": "4", "FrameRateLimit": "0"},
            )
        self.assertIn("Не удалось сохранить настройки", str(ctx.exception))
        self.assertEqual(_read_file(fake, SETTINGS_PATH), ORIGINAL_LF.encode("utf-8"))
        self.assertEqual(_read_file(fake, BACKUP_PATH), ORIGINAL_LF.encode("utf-8"))
        self.assertTrue(_no_tmp_files(fake))


if __name__ == "__main__":
    unittest.main()
