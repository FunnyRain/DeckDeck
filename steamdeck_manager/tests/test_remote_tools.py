"""Unit-тесты новых инструментов пульта: media_control, clipboard_sync,
network_speed и расширений remote_input (мышь/клавиатура для экранного потока).

Все тесты без сети: SSH подменяется :class:`RecordingSSH`, локальный буфер
обмена — внедряемыми функциями или фальшивым модулем ``tkinter``.
"""

from __future__ import annotations

import base64
import shlex
import sys
import types
import unittest
from unittest import mock

from steamdeck_manager.core import CommandResult, DeckSSHError
from steamdeck_manager.core import clipboard_sync as cs
from steamdeck_manager.core import media_control as mc
from steamdeck_manager.core import network_speed as ns
from steamdeck_manager.core.deck_ops import REMOTE_ENV_PREFIX
from steamdeck_manager.core.remote_input import (
    RemoteInput,
    build_xdotool_click_command,
    build_xdotool_prefix,
    build_xdotool_scroll_command,
    relative_to_pixels,
)
from steamdeck_manager.tests.fakes import RecordingSSH


# ===========================================================================
# 1. media_control: чистые построители и парсеры
# ===========================================================================

class TestMediaControlPure(unittest.TestCase):
    def test_validate_percent(self) -> None:
        self.assertEqual(mc.validate_percent(0), 0)
        self.assertEqual(mc.validate_percent(100), 100)
        self.assertEqual(mc.validate_percent("50"), 50)
        self.assertEqual(mc.validate_percent(49.6), 50)
        for bad in (-1, 101, "abc", None, True, False, float("nan"), float("inf"), -0.1, 100.4):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    mc.validate_percent(bad)

    def test_playerctl_commands(self) -> None:
        status = mc.build_playerctl_status_command()
        self.assertTrue(status.startswith(REMOTE_ENV_PREFIX))
        self.assertTrue(status.endswith("playerctl status"))
        with_player = mc.build_playerctl_status_command("spotify")
        self.assertIn("playerctl -p spotify status", with_player)
        with self.assertRaises(ValueError):
            mc.build_playerctl_status_command("bad player; rm -rf /")

        meta = mc.build_playerctl_metadata_command()
        self.assertIn("playerctl metadata --format '{{artist}}|{{title}}|{{album}}'", meta)
        meta_p = mc.build_playerctl_metadata_command("vlc")
        self.assertIn("playerctl -p vlc metadata --format '{{artist}}|{{title}}|{{album}}'", meta_p)

        dbus = mc.build_dbus_status_command()
        self.assertTrue(dbus.startswith(REMOTE_ENV_PREFIX))
        self.assertIn("dbus-send --session --print-reply", dbus)
        self.assertIn("--dest=org.mpris.MediaPlayer2.steam", dbus)
        self.assertIn("org.freedesktop.DBus.Properties.Get", dbus)
        self.assertIn("string:org.mpris.MediaPlayer2.Player", dbus)
        self.assertIn("string:PlaybackStatus", dbus)
        with self.assertRaises(ValueError):
            mc.build_dbus_status_command("bad;dest")

    def test_media_status_command(self) -> None:
        cmd = mc.build_media_status_command()
        self.assertTrue(cmd.startswith(REMOTE_ENV_PREFIX))
        self.assertIn("playerctl status", cmd)
        self.assertIn("{{artist}}|{{title}}|{{album}}", cmd)
        self.assertIn("dbus-send", cmd)
        self.assertIn("@@MEDIA_STATUS@@", cmd)
        self.assertIn("@@MEDIA_META@@", cmd)

    def test_media_action_commands(self) -> None:
        for action in mc.MEDIA_ACTIONS:
            with self.subTest(action=action):
                plain = mc.build_playerctl_action_command(action)
                self.assertTrue(plain.startswith(REMOTE_ENV_PREFIX))
                self.assertTrue(plain.endswith(f"playerctl {action}"))
                self.assertIn(f"playerctl {action}", mc.build_media_action_command(action))
        self.assertIn("playerctl -p spotify next", mc.build_playerctl_action_command("next", "spotify"))
        self.assertIn("Player.PlayPause", mc.build_media_action_command("play-pause"))
        self.assertIn("Player.Next", mc.build_media_action_command("next"))
        self.assertIn("Player.Previous", mc.build_media_action_command("previous"))
        self.assertIn("Player.Stop", mc.build_media_action_command("stop"))
        for bad in ("", "toggle", "rewind", None):
            with self.assertRaises(ValueError):
                mc.build_media_action_command(bad)  # type: ignore[arg-type]
            with self.assertRaises(ValueError):
                mc.build_playerctl_action_command(bad)  # type: ignore[arg-type]

    def test_parse_playback_status(self) -> None:
        self.assertEqual(mc.parse_playback_status("Playing\n"), "playing")
        self.assertEqual(mc.parse_playback_status("Paused"), "paused")
        self.assertEqual(mc.parse_playback_status("  Stopped  "), "stopped")
        self.assertEqual(mc.parse_playback_status('variant       string "Playing"'), "playing")
        self.assertEqual(mc.parse_playback_status('string "Paused"'), "paused")
        self.assertEqual(mc.parse_playback_status(""), "")
        self.assertEqual(mc.parse_playback_status("No players found"), "")
        self.assertEqual(mc.parse_playback_status('string "Buffering"'), "")

    def test_parse_media_metadata(self) -> None:
        self.assertEqual(
            mc.parse_media_metadata("Artist|Title|Album\n"),
            {"artist": "Artist", "title": "Title", "album": "Album"},
        )
        self.assertEqual(
            mc.parse_media_metadata("|Only Title|\n"),
            {"artist": "", "title": "Only Title", "album": ""},
        )
        self.assertEqual(
            mc.parse_media_metadata("Artist|Title|Album|Deluxe"),
            {"artist": "Artist", "title": "Title", "album": "Album|Deluxe"},
        )
        self.assertEqual(
            mc.parse_media_metadata("Plain Title"),
            {"artist": "", "title": "Plain Title", "album": ""},
        )
        self.assertEqual(mc.parse_media_metadata(""), {"artist": "", "title": "", "album": ""})

    def test_parse_media_status_output(self) -> None:
        text = "@@MEDIA_STATUS@@\nPlaying\n@@MEDIA_META@@\nArtist|Song|Album\n"
        status = mc.parse_media_status_output(text)
        self.assertIsInstance(status, mc.MediaStatus)
        self.assertEqual(status.status, "playing")
        self.assertEqual(status.artist, "Artist")
        self.assertEqual(status.title, "Song")
        self.assertEqual(status.album, "Album")
        self.assertEqual(status.source, "playerctl")
        self.assertEqual(status.track, "Artist — Song")
        self.assertTrue(status.is_playing)

        dbus_text = '@@MEDIA_STATUS@@\nmethod return\nvariant string "Paused"\n@@MEDIA_META@@\n\n'
        status2 = mc.parse_media_status_output(dbus_text)
        self.assertEqual(status2.status, "paused")
        self.assertEqual(status2.source, "dbus")
        self.assertEqual(status2.track, "")
        self.assertFalse(status2.is_playing)

        raw = mc.parse_media_status_output("Playing\r\n")
        self.assertEqual(raw.status, "playing")
        self.assertEqual(raw.track, "")
        empty = mc.parse_media_status_output("")
        self.assertEqual(empty.status, "")
        self.assertEqual(empty.source, "")

        only_title = mc.parse_media_status_output("@@MEDIA_STATUS@@\nStopped\n@@MEDIA_META@@\n|Title|\n")
        self.assertEqual(only_title.track, "Title")

    def test_brightness_commands(self) -> None:
        get_cmd = mc.build_brightness_get_command()
        self.assertTrue(get_cmd.startswith(REMOTE_ENV_PREFIX))
        self.assertIn("brightnessctl -m", get_cmd)
        self.assertIn("/sys/class/backlight/*", get_cmd)
        self.assertIn("max_brightness", get_cmd)

        set_cmd = mc.build_brightness_set_command(50)
        self.assertTrue(set_cmd.startswith(REMOTE_ENV_PREFIX))
        self.assertIn("brightnessctl set 50%", set_cmd)
        self.assertIn("/sys/class/backlight/*", set_cmd)
        self.assertIn("m * 50 + 50", set_cmd)
        self.assertIn("sudo", mc.build_brightness_set_command(50, use_sudo=True))
        self.assertTrue(mc.build_brightness_set_command(50, use_sudo=True).startswith("sudo -S -p '' sh -c "))
        dev_cmd = mc.build_brightness_set_command(30, device="intel_backlight")
        self.assertIn("brightnessctl -d intel_backlight set 30%", dev_cmd)
        with self.assertRaises(ValueError):
            mc.build_brightness_set_command(101)
        with self.assertRaises(ValueError):
            mc.build_brightness_set_command(-1)
        with self.assertRaises(ValueError):
            mc.build_brightness_set_command(50, device="bad; rm -rf /")

    def test_parse_brightness_output(self) -> None:
        self.assertEqual(mc.parse_brightness_output("intel_backlight,backlight,960,48%,2000\n"), 48)
        self.assertEqual(mc.parse_brightness_output("960,2000\n"), 48)
        self.assertEqual(mc.parse_brightness_output("0,2000"), 0)
        self.assertEqual(mc.parse_brightness_output("2000,2000"), 100)
        self.assertEqual(mc.parse_brightness_output("50%\n"), 50)
        self.assertEqual(mc.parse_brightness_output("50"), 50)
        self.assertEqual(mc.parse_brightness_output("120%"), 100)
        self.assertEqual(mc.parse_brightness_output("warning\n75%\n"), 75)
        for bad in ("", "garbage", "60,0", "abc,2000", "0,0", "120", "-5%"):
            with self.subTest(bad=bad):
                self.assertIsNone(mc.parse_brightness_output(bad))

    def test_volume_commands_and_parser(self) -> None:
        get_cmd = mc.build_volume_get_command()
        self.assertTrue(get_cmd.startswith(REMOTE_ENV_PREFIX))
        self.assertIn("pactl get-sink-volume @DEFAULT_SINK@", get_cmd)
        self.assertIn("wpctl get-volume @DEFAULT_AUDIO_SINK@", get_cmd)

        set_cmd = mc.build_volume_set_command(50)
        self.assertIn("pactl set-sink-volume @DEFAULT_SINK@ 50%", set_cmd)
        self.assertIn("wpctl set-volume @DEFAULT_AUDIO_SINK@ 0.50", set_cmd)
        cmd100 = mc.build_volume_set_command(100)
        self.assertIn("pactl set-sink-volume @DEFAULT_SINK@ 100%", cmd100)
        self.assertIn("wpctl set-volume @DEFAULT_AUDIO_SINK@ 1.00", cmd100)
        self.assertNotIn("0.100", cmd100)
        self.assertIn("wpctl set-volume @DEFAULT_AUDIO_SINK@ 0.05", mc.build_volume_set_command(5))
        with self.assertRaises(ValueError):
            mc.build_volume_set_command(150)

        toggle = mc.build_volume_mute_toggle_command()
        self.assertIn("pactl set-sink-mute @DEFAULT_SINK@ toggle", toggle)
        self.assertIn("wpctl set-mute @DEFAULT_AUDIO_SINK@ toggle", toggle)
        self.assertIn("pactl set-sink-mute @DEFAULT_SINK@ 1", mc.build_volume_mute_set_command(True))
        self.assertIn("wpctl set-mute @DEFAULT_AUDIO_SINK@ 1", mc.build_volume_mute_set_command(True))
        self.assertIn("pactl set-sink-mute @DEFAULT_SINK@ 0", mc.build_volume_mute_set_command(False))
        self.assertIn("wpctl set-mute @DEFAULT_AUDIO_SINK@ 0", mc.build_volume_mute_set_command(0))  # type: ignore[arg-type]

        pactl = "Volume: front-left: 32768 /  50% / -18.06 dB,   front-right: 32768 /  50% / -18.06 dB\n"
        self.assertEqual(mc.parse_volume_output(pactl), 50)
        self.assertEqual(mc.parse_volume_output("Volume: 0.65\n"), 65)
        self.assertEqual(mc.parse_volume_output("Volume: 0.65 [MUTED]"), 65)
        self.assertEqual(mc.parse_volume_output("Volume: 1.20"), 100)
        self.assertEqual(mc.parse_volume_output("Volume: 0.00"), 0)
        for bad in ("", "garbage", "Volume: abc"):
            with self.subTest(bad=bad):
                self.assertIsNone(mc.parse_volume_output(bad))

    def test_notify_command(self) -> None:
        cmd = mc.build_notify_command("Привет, Deck!")
        self.assertTrue(cmd.startswith(REMOTE_ENV_PREFIX))
        self.assertIn("notify-send -a DeckDeck -u normal -- DeckDeck 'Привет, Deck!'", cmd)
        self.assertIn("kdialog --title DeckDeck --passivepopup 'Привет, Deck!' 6", cmd)
        self.assertIn("zenity --notification --title DeckDeck --text 'Привет, Deck!'", cmd)

        danger = 'Текст"; rm -rf / # $(reboot)'
        cmd2 = mc.build_notify_command(danger, title="Заголовок", urgency="critical")
        self.assertIn("-u critical", cmd2)
        self.assertIn(shlex.quote(danger), cmd2)
        self.assertIn(shlex.quote("Заголовок"), cmd2)
        # Экранированный текст — один аргумент, без инъекции.
        self.assertNotIn(f"-- {danger}", cmd2)

        for kwargs in (
            {"text": ""},
            {"text": "   "},
            {"text": None},
            {"text": "x" * (mc.MAX_NOTIFY_TEXT + 1)},
            {"text": "ok", "urgency": "urgent"},
        ):
            with self.subTest(kwargs=kwargs):
                with self.assertRaises(ValueError):
                    mc.build_notify_command(**kwargs)  # type: ignore[arg-type]


class TestMediaControlRemote(unittest.TestCase):
    def test_fetch_media_status(self) -> None:
        ssh = RecordingSSH([
            CommandResult("", "@@MEDIA_STATUS@@\nPlaying\n@@MEDIA_META@@\nArtist|Song|Album\n", "", 0)
        ])
        status = mc.fetch_media_status(ssh)
        self.assertEqual(status.status, "playing")
        self.assertEqual(status.track, "Artist — Song")
        self.assertEqual(len(ssh.calls), 1)
        self.assertIn("playerctl status", ssh.calls[0])
        self.assertEqual(ssh.commands[0][1], 10.0)

        failing = RecordingSSH([DeckSSHError("обрыв связи")])
        with self.assertRaises(DeckSSHError):
            mc.fetch_media_status(failing)

        # Ненулевой код возврата без вывода — пустой статус, без исключения.
        empty = RecordingSSH([CommandResult("", "", "No players found", 1)])
        self.assertEqual(mc.fetch_media_status(empty).status, "")

    def test_media_action_and_wrappers(self) -> None:
        ssh = RecordingSSH()
        mc.media_action(ssh, "next")
        self.assertIn("playerctl next", ssh.calls[0])
        self.assertIn("dbus-send", ssh.calls[0])
        mc.media_play_pause(ssh)
        self.assertIn("playerctl play-pause", ssh.calls[1])
        mc.media_next(ssh)
        self.assertIn("playerctl next", ssh.calls[2])
        mc.media_previous(ssh)
        self.assertIn("playerctl previous", ssh.calls[3])
        mc.media_stop(ssh)
        self.assertIn("playerctl stop", ssh.calls[4])

        before = len(ssh.calls)
        with self.assertRaises(ValueError):
            mc.media_action(ssh, "explode")
        self.assertEqual(len(ssh.calls), before)

        bad = RecordingSSH([CommandResult("", "", "No players found", 1)])
        with self.assertRaises(DeckSSHError) as ctx:
            mc.media_play_pause(bad)
        self.assertIn("No players found", str(ctx.exception))
        self.assertIn("плеера", str(ctx.exception))

    def test_brightness_and_volume_remote(self) -> None:
        ssh = RecordingSSH([
            CommandResult("", "intel_backlight,backlight,960,48%,2000\n", "", 0),
            CommandResult("", "Volume: front-left: 32768 /  50% / -18 dB\n", "", 0),
        ])
        self.assertEqual(mc.fetch_brightness(ssh), 48)
        self.assertEqual(mc.fetch_volume(ssh), 50)
        self.assertIn("brightnessctl -m", ssh.calls[0])
        self.assertIn("pactl get-sink-volume", ssh.calls[1])

        ssh2 = RecordingSSH()
        mc.set_volume(ssh2, 42)
        mc.toggle_mute(ssh2)
        mc.set_mute(ssh2, True)
        self.assertIn("pactl set-sink-volume @DEFAULT_SINK@ 42%", ssh2.calls[0])
        self.assertIn("set-sink-mute @DEFAULT_SINK@ toggle", ssh2.calls[1])
        self.assertIn("set-sink-mute @DEFAULT_SINK@ 1", ssh2.calls[2])

        failing = RecordingSSH([CommandResult("", "", "pactl: command not found", 127)])
        with self.assertRaises(DeckSSHError) as ctx:
            mc.set_volume(failing, 10)
        self.assertIn("громкость", str(ctx.exception))
        self.assertIn("pactl: command not found", str(ctx.exception))
        with self.assertRaises(DeckSSHError):
            mc.toggle_mute(RecordingSSH([CommandResult("", "", "fail", 1)]))
        with self.assertRaises(DeckSSHError):
            mc.set_mute(RecordingSSH([CommandResult("", "", "fail", 1)]), False)

        before = len(ssh2.calls)
        with self.assertRaises(ValueError):
            mc.set_volume(ssh2, 200)
        self.assertEqual(len(ssh2.calls), before)

    def test_set_brightness_plain_sudo_fallback_and_errors(self) -> None:
        # 1) Сразу без sudo — одна команда.
        ssh = RecordingSSH([CommandResult("", "", "", 0)])
        mc.set_brightness(ssh, 40)
        self.assertEqual(len(ssh.calls), 1)
        self.assertIn("brightnessctl set 40%", ssh.calls[0])
        self.assertNotIn("sudo", ssh.calls[0])
        self.assertIsNone(ssh.commands[0][2])

        # 2) Первая попытка без прав, пароль передан — повтор через sudo -S.
        ssh2 = RecordingSSH([
            CommandResult("", "", "Permission denied", 1),
            CommandResult("", "", "", 0),
        ])
        mc.set_brightness(ssh2, 70, sudo_password="secret")
        self.assertEqual(len(ssh2.calls), 2)
        self.assertNotIn("sudo", ssh2.calls[0])
        self.assertTrue(ssh2.calls[1].startswith("sudo -S -p '' sh -c "))
        self.assertIn("70", ssh2.calls[1])
        self.assertEqual(ssh2.commands[1][2], "secret\n")

        # 3) Первая попытка не удалась, пароля нет — понятная ошибка.
        ssh3 = RecordingSSH([CommandResult("", "", "Permission denied", 1)])
        with self.assertRaises(DeckSSHError) as ctx:
            mc.set_brightness(ssh3, 30)
        message = str(ctx.exception)
        self.assertIn("яркость", message.lower())
        self.assertIn("sudo", message)
        self.assertIn("Permission denied", message)
        self.assertEqual(len(ssh3.calls), 1)

        # 4) Не удалась и sudo-попытка.
        ssh4 = RecordingSSH([
            CommandResult("", "", "Permission denied", 1),
            CommandResult("", "", "Sorry, try again.", 1),
        ])
        with self.assertRaises(DeckSSHError) as ctx:
            mc.set_brightness(ssh4, 30, sudo_password="wrong")
        self.assertIn("Sorry, try again.", str(ctx.exception))
        self.assertEqual(len(ssh4.calls), 2)

        # 5) Некорректный процент — ValueError до SSH.
        ssh5 = RecordingSSH()
        with self.assertRaises(ValueError):
            mc.set_brightness(ssh5, -5)
        self.assertEqual(ssh5.calls, [])

    def test_send_notification(self) -> None:
        ssh = RecordingSSH()
        mc.send_notification(ssh, "Готово", title="DeckDeck", urgency="low")
        self.assertEqual(len(ssh.calls), 1)
        self.assertIn("notify-send -a DeckDeck -u low -- DeckDeck 'Готово'", ssh.calls[0])

        with self.assertRaises(ValueError):
            mc.send_notification(ssh, "")
        self.assertEqual(len(ssh.calls), 1)

        bad = RecordingSSH([CommandResult("", "", "notify-send не найден", 1)])
        with self.assertRaises(DeckSSHError) as ctx:
            mc.send_notification(bad, "Тест")
        self.assertIn("уведомление", str(ctx.exception).lower())
        self.assertIn("notify-send не найден", str(ctx.exception))


# ===========================================================================
# 2. clipboard_sync
# ===========================================================================

class TestClipboardSyncPure(unittest.TestCase):
    def test_encode_decode_roundtrip_and_limits(self) -> None:
        for text in ("", "hello", "Привет, Deck!\nвторая строка", "emoji 🎮 and \t tabs"):
            with self.subTest(text=text):
                encoded = cs.encode_clipboard_text(text)
                self.assertEqual(base64.b64decode(encoded).decode("utf-8"), text)
                self.assertEqual(cs.decode_clipboard_text(encoded), text)
        self.assertEqual(cs.decode_clipboard_text(""), "")

        raw = "a" * 100
        self.assertEqual(cs.decode_clipboard_text(cs.encode_clipboard_text(raw, max_bytes=100), max_bytes=100), raw)
        with self.assertRaises(ValueError):
            cs.encode_clipboard_text("a" * 101, max_bytes=100)
        encoded_big = cs.encode_clipboard_text("a" * 101)
        with self.assertRaises(ValueError):
            cs.decode_clipboard_text(encoded_big, max_bytes=100)
        # Кириллица: лимит считается в байтах UTF-8 (2 байта на букву).
        with self.assertRaises(ValueError):
            cs.encode_clipboard_text("я" * 51, max_bytes=100)
        self.assertEqual(cs.decode_clipboard_text(cs.encode_clipboard_text("я" * 50, max_bytes=100), max_bytes=100), "я" * 50)

    def test_copy_command(self) -> None:
        text = "Привет\nмир ' кавычки"
        cmd = cs.build_remote_copy_command(text)
        self.assertTrue(cmd.startswith("umask 077; "))
        self.assertIn(cs.CLIPBOARD_FILE, cmd)
        self.assertIn(base64.b64encode(text.encode("utf-8")).decode("ascii"), cmd)
        self.assertIn(REMOTE_ENV_PREFIX, cmd)
        self.assertIn("WAYLAND_DISPLAY=wayland-0", cmd)
        self.assertIn("DISPLAY=:0", cmd)
        self.assertIn("XAUTHORITY", cmd)
        self.assertIn("wl-copy", cmd)
        self.assertIn("gamescope-0", cmd)
        self.assertIn("xclip -selection clipboard -i", cmd)
        self.assertIn("@@CLIP_SET@@", cmd)
        # Исходный текст не попадает в команду открытым текстом.
        self.assertNotIn("кавычки", cmd)
        with self.assertRaises(ValueError):
            cs.build_remote_copy_command("x" * (cs.MAX_CLIPBOARD_BYTES + 1))

    def test_paste_command(self) -> None:
        cmd = cs.build_remote_paste_command()
        self.assertIn(REMOTE_ENV_PREFIX, cmd)
        self.assertIn("WAYLAND_DISPLAY=wayland-0", cmd)
        self.assertIn("wl-paste --no-newline", cmd)
        self.assertIn("gamescope-0", cmd)
        self.assertIn("xclip -selection clipboard -o", cmd)
        self.assertIn(cs.CLIPBOARD_FILE, cmd)
        self.assertIn("base64", cmd)
        self.assertIn("@@CLIP_SOURCE@@", cmd)
        self.assertIn("@@CLIP_B64@@", cmd)
        self.assertIn("deckdeck-clipboard-pull", cmd)

    def test_parse_copy_output(self) -> None:
        self.assertEqual(cs.parse_copy_output("@@CLIP_SET@@wl-copy\n"), "wl-copy")
        self.assertEqual(cs.parse_copy_output("prefix\r\n@@CLIP_SET@@xclip\r\n"), "xclip")
        self.assertEqual(cs.parse_copy_output("@@CLIP_SET@@file"), "file")
        self.assertEqual(cs.parse_copy_output("@@CLIP_SET@@\n"), "file")
        self.assertEqual(cs.parse_copy_output("no marker"), "")

    def test_parse_paste_output(self) -> None:
        text = "Строка 1\nСтрока 2 🎮"
        b64 = base64.b64encode(text.encode("utf-8")).decode("ascii")
        for source in ("wl-paste", "xclip", "file"):
            with self.subTest(source=source):
                raw = f"@@CLIP_SOURCE@@{source}\n@@CLIP_B64@@{b64}\n"
                result = cs.parse_paste_output(raw)
                self.assertIsInstance(result, cs.ClipboardResult)
                self.assertEqual(result.text, text)
                self.assertEqual(result.source, source)

        none = cs.parse_paste_output("@@CLIP_SOURCE@@none\n@@CLIP_B64@@\n")
        self.assertEqual(none.text, "")
        self.assertEqual(none.source, "none")
        self.assertEqual(cs.parse_paste_output("").source, "")
        self.assertEqual(cs.parse_paste_output("").text, "")

        # Пустой буфер от wl-paste.
        empty_wl = cs.parse_paste_output("@@CLIP_SOURCE@@wl-paste\n@@CLIP_B64@@\n")
        self.assertEqual(empty_wl.text, "")
        self.assertEqual(empty_wl.source, "wl-paste")

        # Перенос base64 на несколько строк.
        wrapped = "\n".join(b64[i:i + 8] for i in range(0, len(b64), 8))
        multi = cs.parse_paste_output(f"@@CLIP_SOURCE@@file\n@@CLIP_B64@@\n{wrapped}\n")
        self.assertEqual(multi.text, text)
        self.assertEqual(multi.source, "file")

        big_b64 = base64.b64encode(b"x" * 101).decode("ascii")
        with self.assertRaises(ValueError):
            cs.parse_paste_output(f"@@CLIP_SOURCE@@file\n@@CLIP_B64@@{big_b64}\n", max_bytes=100)

    def test_push_pull_clipboard_remote(self) -> None:
        text = "Общий буфер ПК ↔ Deck\nстрока 2"
        b64 = base64.b64encode(text.encode("utf-8")).decode("ascii")
        ssh = RecordingSSH([
            CommandResult("", "@@CLIP_SET@@wl-copy\n", "", 0),
            CommandResult("", f"@@CLIP_SOURCE@@wl-paste\n@@CLIP_B64@@{b64}\n", "", 0),
            CommandResult("", "@@CLIP_SET@@file\n", "", 0),
            CommandResult("", "@@CLIP_SOURCE@@none\n@@CLIP_B64@@\n", "", 0),
        ])
        self.assertEqual(cs.push_clipboard(ssh, text), "wl-copy")
        self.assertIn("base64 -d >", ssh.calls[0])
        self.assertEqual(ssh.commands[0][1], 10.0)

        pulled = cs.pull_clipboard(ssh)
        self.assertEqual(pulled.text, text)
        self.assertEqual(pulled.source, "wl-paste")
        self.assertIn("wl-paste", ssh.calls[1])

        self.assertEqual(cs.push_clipboard(ssh, "abc"), "file")
        empty = cs.pull_clipboard(ssh)
        self.assertEqual(empty.text, "")
        self.assertEqual(empty.source, "none")

        # Ошибки выполнения.
        failing = RecordingSSH([CommandResult("", "", "base64: write error", 1)])
        with self.assertRaises(DeckSSHError) as ctx:
            cs.push_clipboard(failing, "abc")
        self.assertIn("base64: write error", str(ctx.exception))
        failing_pull = RecordingSSH([CommandResult("", "", "ssh broken", 255)])
        with self.assertRaises(DeckSSHError):
            cs.pull_clipboard(failing_pull)

        # Превышение лимита — ValueError до SSH-вызова.
        untouched = RecordingSSH()
        with self.assertRaises(ValueError):
            cs.push_clipboard(untouched, "я" * 60000)
        self.assertEqual(untouched.calls, [])

        big_b64 = base64.b64encode(b"z" * 200).decode("ascii")
        too_big = RecordingSSH([CommandResult("", f"@@CLIP_SOURCE@@file\n@@CLIP_B64@@{big_b64}\n", "", 0)])
        with self.assertRaises(ValueError):
            cs.pull_clipboard(too_big, max_bytes=100)

    def test_high_level_with_injected_local_clipboard(self) -> None:
        store: dict[str, str] = {"local": "Текст с ПК"}

        def get_local() -> str:
            return store["local"]

        def set_local(value: str) -> None:
            store["local"] = value

        b64_capture: list[str] = []

        class CaptureSSH(RecordingSSH):
            def exec(self, command, timeout=None, stdin_text=None):
                result = super().exec(command, timeout, stdin_text)
                if "base64 -d >" in command:
                    after = command.split("printf '%s' ", 1)[1]
                    token = shlex.split(after)[0]
                    b64_capture.append(token)
                return result

        ssh = CaptureSSH([
            CommandResult("", "@@CLIP_SET@@wl-copy\n", "", 0),
            CommandResult("", f"@@CLIP_SOURCE@@xclip\n@@CLIP_B64@@{base64.b64encode(b'from deck').decode()}\n", "", 0),
            CommandResult("", "@@CLIP_SOURCE@@file\n@@CLIP_B64@@\n", "", 0),
            CommandResult("", "@@CLIP_SOURCE@@none\n@@CLIP_B64@@\n", "", 0),
        ])
        source = cs.push_local_clipboard_to_deck(ssh, get_local=get_local)
        self.assertEqual(source, "wl-copy")
        self.assertEqual(base64.b64decode(b64_capture[0]).decode("utf-8"), "Текст с ПК")

        result = cs.pull_deck_clipboard_to_local(ssh, set_local=set_local)
        self.assertEqual(result.text, "from deck")
        self.assertEqual(result.source, "xclip")
        self.assertEqual(store["local"], "from deck")

        # Пустой буфер Deck (источник file) → локальный тоже очищается.
        result_empty = cs.pull_deck_clipboard_to_local(ssh, set_local=set_local)
        self.assertEqual(result_empty.source, "file")
        self.assertEqual(store["local"], "")

        # Нет источников на Deck (source=none) → локальный буфер ПК не трогаем.
        store["local"] = "не трогать"
        result_none = cs.pull_deck_clipboard_to_local(ssh, set_local=set_local)
        self.assertEqual(result_none.source, "none")
        self.assertEqual(store["local"], "не трогать")

        # Пустой буфер ПК — ошибка до SSH-вызова.
        store["local"] = ""
        before = len(ssh.calls)
        with self.assertRaises(cs.ClipboardError):
            cs.push_local_clipboard_to_deck(ssh, get_local=get_local)
        self.assertEqual(len(ssh.calls), before)

    def test_local_clipboard_with_fake_tkinter(self) -> None:
        class FakeTclError(Exception):
            pass

        class FakeRoot:
            def __init__(self):
                self.withdrawn = False
                self.clipboard = "initial"
                self.destroyed = False
                self.updated = False
                self.cleared = False
                self.appended: list[str] = []
                self.get_error: Exception | None = None

            def withdraw(self):
                self.withdrawn = True

            def clipboard_get(self, selection="CLIPBOARD"):
                if self.get_error is not None:
                    raise self.get_error
                return self.clipboard

            def clipboard_clear(self):
                self.cleared = True
                self.clipboard = ""

            def clipboard_append(self, value):
                self.appended.append(value)
                self.clipboard += value

            def update(self):
                self.updated = True

            def destroy(self):
                self.destroyed = True

        created: list[FakeRoot] = []

        def make_root():
            root = FakeRoot()
            created.append(root)
            return root

        fake_tk = types.ModuleType("tkinter")
        fake_tk.TclError = FakeTclError  # type: ignore[attr-defined]
        fake_tk.Tk = make_root  # type: ignore[attr-defined]

        with mock.patch.dict(sys.modules, {"tkinter": fake_tk}):
            root = FakeRoot()
            root.clipboard = "Буфер ПК"
            created.clear()
            fake_tk.Tk = lambda: (created.append(root) or root)  # type: ignore[attr-defined]
            self.assertEqual(cs.get_local_clipboard(), "Буфер ПК")
            self.assertTrue(root.withdrawn)
            self.assertTrue(root.destroyed)

            # Пустой буфер (TclError) → "".
            root2 = FakeRoot()
            root2.get_error = FakeTclError("CLIPBOARD contains no data")
            fake_tk.Tk = lambda: root2  # type: ignore[attr-defined]
            self.assertEqual(cs.get_local_clipboard(), "")

            # Запись в буфер: clear → append → update → destroy.
            root3 = FakeRoot()
            fake_tk.Tk = lambda: root3  # type: ignore[attr-defined]
            cs.set_local_clipboard("Новый текст")
            self.assertTrue(root3.cleared)
            self.assertEqual(root3.appended, ["Новый текст"])
            self.assertEqual(root3.clipboard, "Новый текст")
            self.assertTrue(root3.updated)
            self.assertTrue(root3.destroyed)

            # Ошибка создания окна → ClipboardError.
            def broken_root():
                raise RuntimeError("no display")

            fake_tk.Tk = broken_root  # type: ignore[attr-defined]
            with self.assertRaises(cs.ClipboardError):
                cs.get_local_clipboard()
            with self.assertRaises(cs.ClipboardError):
                cs.set_local_clipboard("x")


# ===========================================================================
# 3. network_speed
# ===========================================================================

PING_OK_SAMPLE = """PING 1.1.1.1 (1.1.1.1) 56(84) bytes of data.

--- 1.1.1.1 ping statistics ---
3 packets transmitted, 3 received, 0% packet loss, time 2003ms
rtt min/avg/max/mdev = 12.300/13.400/14.500/0.900 ms
"""

PING_LOSS_SAMPLE = """PING cdn.akamai.steamstatic.com (23.0.0.1) 56(84) bytes of data.

--- cdn.akamai.steamstatic.com ping statistics ---
3 packets transmitted, 0 received, 100% packet loss, time 2040ms
"""


def make_speedtest_output(
    cf_curl: str = "200 12500000 0.812 10000000",
    steam_curl: str = "200 6250000 1.500 1875000",
    ping_cf: str = PING_OK_SAMPLE,
    ping_steam: str = PING_LOSS_SAMPLE,
    dns_cf: str = "104.16.0.1 12 0",
    dns_steam: str = "23.0.0.1 25 0",
) -> str:
    sections = [
        ("ping 1.1.1.1", ping_cf),
        ("ping cdn.akamai.steamstatic.com", ping_steam),
        ("dns speed.cloudflare.com", dns_cf),
        ("dns cdn.akamai.steamstatic.com", dns_steam),
        ("curl cloudflare", cf_curl),
        ("curl steam", steam_curl),
    ]
    parts: list[str] = []
    for header, body in sections:
        parts.append(f"@@SPEEDTEST@@{header}\n{body}\n")
    return "".join(parts)


class TestNetworkSpeedPure(unittest.TestCase):
    def test_constants(self) -> None:
        self.assertEqual(ns.CLOUDFLARE_SPEED_URL, "https://speed.cloudflare.com/__down?bytes=10000000")
        self.assertEqual(ns.STEAM_CDN_URL, "https://cdn.akamai.steamstatic.com/client/installer/steam.deb")
        self.assertEqual(ns.PING_COUNT, 3)
        self.assertEqual(ns.PING_HOSTS, ("1.1.1.1", "cdn.akamai.steamstatic.com"))
        self.assertEqual(
            tuple(name for name, _url in ns.SPEEDTEST_TARGETS), ("cloudflare", "steam")
        )

    def test_curl_speed_command(self) -> None:
        cmd = ns.build_curl_speed_command(ns.CLOUDFLARE_SPEED_URL)
        self.assertIn("curl -fsSL -o /dev/null", cmd)
        self.assertIn("-w '%{http_code} %{speed_download} %{time_total} %{size_download}'", cmd)
        self.assertIn("--max-time 15", cmd)
        self.assertIn(ns.CLOUDFLARE_SPEED_URL, cmd)
        custom = ns.build_curl_speed_command(ns.STEAM_CDN_URL, max_time=7)
        self.assertIn("--max-time 7", custom)
        self.assertIn(ns.STEAM_CDN_URL, custom)
        for bad_url in ("ftp://example.com/x", "file:///etc/passwd", "https://x y", "https://a'b", "", None):
            with self.subTest(bad_url=bad_url):
                with self.assertRaises(ValueError):
                    ns.build_curl_speed_command(bad_url)  # type: ignore[arg-type]
        for bad_time in (0, -1, 121, "abc", True, None):
            with self.subTest(bad_time=bad_time):
                with self.assertRaises(ValueError):
                    ns.build_curl_speed_command(ns.CLOUDFLARE_SPEED_URL, max_time=bad_time)

    def test_ping_and_dns_commands(self) -> None:
        cmd = ns.build_ping_command("1.1.1.1")
        self.assertEqual(cmd, "ping -n -c 3 -W 2 -q 1.1.1.1 2>&1")
        self.assertIn("-c 5", ns.build_ping_command("cdn.akamai.steamstatic.com", 5))
        for bad_host in ("", "-c 100", "host; rm -rf /", "host name", None):
            with self.subTest(bad_host=bad_host):
                with self.assertRaises(ValueError):
                    ns.build_ping_command(bad_host)  # type: ignore[arg-type]
        for bad_count in (0, 11, "x", True):
            with self.subTest(bad_count=bad_count):
                with self.assertRaises(ValueError):
                    ns.build_ping_command("1.1.1.1", bad_count)

        dns = ns.build_dns_command("speed.cloudflare.com")
        self.assertIn("getent ahosts speed.cloudflare.com", dns)
        self.assertIn("date +%s%N", dns)
        self.assertIn("printf", dns)
        with self.assertRaises(ValueError):
            ns.build_dns_command("bad host; rm")

    def test_build_speedtest_script(self) -> None:
        script = ns.build_speedtest_script()
        self.assertIn("@@SPEEDTEST@@ping 1.1.1.1", script)
        self.assertIn("@@SPEEDTEST@@ping cdn.akamai.steamstatic.com", script)
        self.assertIn("@@SPEEDTEST@@dns speed.cloudflare.com", script)
        self.assertIn("@@SPEEDTEST@@dns cdn.akamai.steamstatic.com", script)
        self.assertIn("@@SPEEDTEST@@curl cloudflare", script)
        self.assertIn("@@SPEEDTEST@@curl steam", script)
        self.assertIn(ns.CLOUDFLARE_SPEED_URL, script)
        self.assertIn(ns.STEAM_CDN_URL, script)
        self.assertIn("curl -fsSL -o /dev/null", script)
        self.assertEqual(script.count("@@SPEEDTEST@@"), 6)

    def test_parse_curl_speed_output(self) -> None:
        sample = ns.parse_curl_speed_output("200 12500000 0.812 10000000\n", name="cloudflare")
        self.assertIsNotNone(sample)
        assert sample is not None
        self.assertTrue(sample.ok)
        self.assertEqual(sample.http_code, 200)
        self.assertAlmostEqual(sample.download_mbps, 100.0)
        self.assertAlmostEqual(sample.time_s, 0.812)
        self.assertEqual(sample.bytes, 10_000_000)

        partial = ns.parse_curl_speed_output("206 6250000 0.5 5000000")
        assert partial is not None
        self.assertTrue(partial.ok)
        self.assertAlmostEqual(partial.download_mbps, 50.0)
        self.assertEqual(partial.bytes, 5_000_000)

        for raw in ("000 0.000 0.000 0", "404 0.0 0.1 0", "500 1000 0.3 10"):
            parsed = ns.parse_curl_speed_output(raw)
            assert parsed is not None
            self.assertFalse(parsed.ok)

        with_error = "curl: (6) Could not resolve host\n200 1000000 2.0 250000\n"
        ok_line = ns.parse_curl_speed_output(with_error)
        assert ok_line is not None
        self.assertTrue(ok_line.ok)
        self.assertAlmostEqual(ok_line.download_mbps, 8.0)

        self.assertIsNone(ns.parse_curl_speed_output(""))
        self.assertIsNone(ns.parse_curl_speed_output("curl: (7) Failed to connect"))

    def test_parse_ping_output(self) -> None:
        ping = ns.parse_ping_output(PING_OK_SAMPLE)
        self.assertIsNotNone(ping)
        assert ping is not None
        self.assertEqual(ping.host, "1.1.1.1")
        self.assertEqual(ping.transmitted, 3)
        self.assertEqual(ping.received, 3)
        self.assertEqual(ping.loss_percent, 0.0)
        self.assertAlmostEqual(ping.min_ms, 12.3)
        self.assertAlmostEqual(ping.avg_ms, 13.4)
        self.assertAlmostEqual(ping.max_ms, 14.5)

        loss = ns.parse_ping_output(PING_LOSS_SAMPLE)
        assert loss is not None
        self.assertEqual(loss.loss_percent, 100.0)
        self.assertEqual(loss.received, 0)
        self.assertIsNone(loss.avg_ms)

        old = (
            "PING example.com (1.2.3.4) 56(84) bytes of data.\n"
            "3 packets transmitted, 3 packets received, 0% packet loss\n"
            "round-trip min/avg/max = 1.0/2.0/3.0 ms\n"
        )
        old_parsed = ns.parse_ping_output(old)
        assert old_parsed is not None
        self.assertAlmostEqual(old_parsed.avg_ms, 2.0)
        self.assertEqual(old_parsed.received, 3)

        self.assertIsNone(ns.parse_ping_output(""))
        self.assertIsNone(ns.parse_ping_output("garbage output"))

    def test_parse_dns_output(self) -> None:
        ok = ns.parse_dns_output("104.16.0.1 12 0", host="speed.cloudflare.com")
        assert ok is not None
        self.assertTrue(ok.ok)
        self.assertEqual(ok.address, "104.16.0.1")
        self.assertEqual(ok.time_ms, 12.0)
        self.assertEqual(ok.host, "speed.cloudflare.com")

        no_time = ns.parse_dns_output("1.2.3.4 - 0")
        assert no_time is not None
        self.assertTrue(no_time.ok)
        self.assertIsNone(no_time.time_ms)

        fail = ns.parse_dns_output("- - 2", host="x")
        assert fail is not None
        self.assertFalse(fail.ok)
        self.assertEqual(fail.address, "")

        self.assertIsNone(ns.parse_dns_output(""))

    def test_parse_speedtest_output(self) -> None:
        result = ns.parse_speedtest_output(make_speedtest_output())
        self.assertTrue(result.has_data)
        self.assertIsNotNone(result.cloudflare)
        self.assertIsNotNone(result.steam)
        assert result.cloudflare is not None and result.steam is not None
        self.assertTrue(result.cloudflare.ok)
        self.assertEqual(result.cloudflare.url, ns.CLOUDFLARE_SPEED_URL)
        self.assertAlmostEqual(result.cloudflare_mbps, 100.0)
        self.assertAlmostEqual(result.steam_mbps, 50.0)
        self.assertAlmostEqual(result.download_mbps, 100.0)

        assert result.ping_cloudflare is not None and result.ping_steam is not None
        self.assertAlmostEqual(result.ping_cloudflare.avg_ms, 13.4)
        self.assertEqual(result.ping_steam.loss_percent, 100.0)
        self.assertAlmostEqual(result.ping_ms, 13.4)

        assert result.dns_cloudflare is not None and result.dns_steam is not None
        self.assertTrue(result.dns_cloudflare.ok)
        self.assertEqual(result.dns_cloudflare.address, "104.16.0.1")
        self.assertAlmostEqual(result.dns_ms, 18.5)

        # CRLF не ломает разбор.
        crlf = ns.parse_speedtest_output(make_speedtest_output().replace("\n", "\r\n"))
        self.assertAlmostEqual(crlf.cloudflare_mbps, 100.0)

        # Ошибка curl: секция с текстом ошибки → ok=False и error.
        broken = ns.parse_speedtest_output(
            make_speedtest_output(cf_curl="curl: (28) Operation timed out", steam_curl="000 0 0 0")
        )
        assert broken.cloudflare is not None and broken.steam is not None
        self.assertFalse(broken.cloudflare.ok)
        self.assertIn("timed out", broken.cloudflare.error)
        self.assertFalse(broken.steam.ok)
        self.assertEqual(broken.cloudflare_mbps, 0.0)
        self.assertEqual(broken.steam_mbps, 0.0)

        # Только Steam CDN доступен → основная скорость берётся оттуда.
        only_steam = ns.parse_speedtest_output(
            make_speedtest_output(
                cf_curl="curl: (6) Could not resolve host",
                steam_curl="200 2500000 1.0 2500000",
                ping_cf="",
                ping_steam="",
                dns_cf="- - 2",
                dns_steam="23.0.0.1 30 0",
            )
        )
        self.assertAlmostEqual(only_steam.download_mbps, 20.0)
        self.assertIsNone(only_steam.ping_ms)
        self.assertAlmostEqual(only_steam.dns_ms, 30.0)

        empty = ns.parse_speedtest_output("")
        self.assertFalse(empty.has_data)
        self.assertIsNone(empty.ping_ms)
        self.assertIsNone(empty.dns_ms)
        self.assertEqual(empty.download_mbps, 0.0)

    def test_run_speed_test_remote(self) -> None:
        ssh = RecordingSSH([CommandResult("", make_speedtest_output(), "", 0)])
        result = ns.run_speed_test(ssh)
        self.assertEqual(len(ssh.calls), 1)
        self.assertIn("@@SPEEDTEST@@curl steam", ssh.calls[0])
        self.assertEqual(ssh.commands[0][1], ns.SPEEDTEST_TIMEOUT)
        self.assertAlmostEqual(result.cloudflare_mbps, 100.0)
        self.assertIn("@@SPEEDTEST@@", result.raw)

        # Ненулевой код возврата, но данные есть — не ошибка.
        partial = RecordingSSH([
            CommandResult("", "@@SPEEDTEST@@curl steam\n200 1000000 1.0 1000000\n", "", 28)
        ])
        partial_result = ns.run_speed_test(partial)
        assert partial_result.steam is not None
        self.assertAlmostEqual(partial_result.steam_mbps, 8.0)

        # Нет данных и ненулевой код — DeckSSHError.
        failing = RecordingSSH([CommandResult("", "", "curl: not found", 127)])
        with self.assertRaises(DeckSSHError) as ctx:
            ns.run_speed_test(failing)
        self.assertIn("curl: not found", str(ctx.exception))

        with self.assertRaises(DeckSSHError):
            ns.run_speed_test(RecordingSSH([DeckSSHError("соединение потеряно")]))


# ===========================================================================
# 4. remote_input: расширения для удалённого рабочего стола
# ===========================================================================

class TestRemoteInputDesktopExtensions(unittest.TestCase):
    def _ri(self, geometry: str = "1280 800\n"):
        ssh = RecordingSSH([CommandResult("", geometry, "", 0)])
        return RemoteInput(ssh), ssh  # type: ignore[arg-type]

    def test_relative_to_pixels(self) -> None:
        self.assertEqual(relative_to_pixels(0.0, 0.0, 1280, 800), (0, 0))
        self.assertEqual(relative_to_pixels(1.0, 1.0, 1280, 800), (1279, 799))
        self.assertEqual(relative_to_pixels(-1.0, -1.0, 1280, 800), (-1279, -799))
        self.assertEqual(relative_to_pixels(0.5, 0.25, 1280, 800), (640, 200))
        # clamp -1..1
        self.assertEqual(relative_to_pixels(5.0, -5.0, 1280, 800), (1279, -799))
        # NaN/мусор → 0
        self.assertEqual(relative_to_pixels(float("nan"), "bad", 1280, 800), (0, 0))  # type: ignore[arg-type]
        self.assertEqual(relative_to_pixels(0.5, 0.5, 1, 1), (0, 0))

    def test_click_and_scroll_builders(self) -> None:
        self.assertEqual(build_xdotool_click_command(1), "xdotool click 1")
        self.assertEqual(build_xdotool_click_command(3), "xdotool click 3")
        self.assertEqual(build_xdotool_click_command(1, double=True), "xdotool click --repeat 2 --delay 80 1")
        self.assertEqual(build_xdotool_scroll_command(1), "xdotool click 4")
        self.assertEqual(build_xdotool_scroll_command(-1), "xdotool click 5")
        self.assertEqual(build_xdotool_scroll_command(3), "xdotool click --repeat 3 --delay 30 4")
        self.assertEqual(build_xdotool_scroll_command(-2), "xdotool click --repeat 2 --delay 30 5")
        self.assertEqual(build_xdotool_scroll_command(0), "")
        with self.assertRaises(ValueError):
            build_xdotool_scroll_command("abc")  # type: ignore[arg-type]

    def test_move_mouse_abs_and_rel(self) -> None:
        ri, ssh = self._ri("1280 800\n")
        prefix = build_xdotool_prefix()
        ri.move_mouse_abs(0.5, 0.5)
        self.assertEqual(ssh.calls[-1], f"{prefix}xdotool mousemove 640 400")

        ri.move_mouse_rel(0.5, 0.5)
        self.assertEqual(ssh.calls[-1], f"{prefix}xdotool mousemove_relative -- 640 400")
        ri.move_mouse_rel(-0.5, 0.0)
        self.assertEqual(ssh.calls[-1], f"{prefix}xdotool mousemove_relative -- -640 0")
        # Нулевое смещение не отправляет команду.
        before = len(ssh.calls)
        ri.move_mouse_rel(0.0, 0.0)
        ri.move_mouse_rel(float("nan"), 0)
        self.assertEqual(len(ssh.calls), before)
        # Геометрия запрошена один раз и закэширована.
        self.assertEqual(sum("getdisplaygeometry" in c for c in ssh.calls), 1)

        # Другой экран.
        ri2, ssh2 = self._ri("1920 1080\n")
        ri2.move_mouse_rel(0.5, 0.5)
        self.assertEqual(ssh2.calls[-1], f"{prefix}xdotool mousemove_relative -- 960 540")

    def test_mouse_click_variants(self) -> None:
        ri, ssh = self._ri()
        prefix = build_xdotool_prefix()
        ri.mouse_click(0.5, 0.5)
        self.assertEqual(ssh.calls[-1], f"{prefix}xdotool mousemove 640 400 click 1")
        ri.mouse_click(0.25, 0.5, "right")
        self.assertTrue(ssh.calls[-1].endswith("xdotool mousemove 320 400 click 3"))
        ri.mouse_click(0.5, 0.5, button="middle", double=True)
        self.assertTrue(ssh.calls[-1].endswith("xdotool mousemove 640 400 click --repeat 2 --delay 80 2"))
        ri.mouse_click("left", double=True)
        self.assertTrue(ssh.calls[-1].endswith("xdotool click --repeat 2 --delay 80 1"))
        ri.mouse_click("right")
        self.assertTrue(ssh.calls[-1].endswith("xdotool click 3"))

        # Клик в текущей позиции не требует геометрии экрана.
        ssh_no_geo = RecordingSSH()
        ri_no_geo = RemoteInput(ssh_no_geo)  # type: ignore[arg-type]
        ri_no_geo.mouse_click("middle")
        self.assertEqual(len(ssh_no_geo.calls), 1)
        self.assertTrue(ssh_no_geo.calls[0].endswith("xdotool click 2"))
        self.assertNotIn("getdisplaygeometry", ssh_no_geo.calls[0])

        with self.assertRaises(ValueError):
            ri.mouse_click("side")
        with self.assertRaises(ValueError):
            ri.mouse_click(0.5, None)  # type: ignore[arg-type]
        with self.assertRaises(ValueError):
            ri.mouse_click(None, 0.5)

    def test_mouse_down_up_variants(self) -> None:
        ri, ssh = self._ri()
        prefix = build_xdotool_prefix()
        ri.mouse_down(0.5, 0.5)
        self.assertEqual(ssh.calls[-1], f"{prefix}xdotool mousemove 640 400 mousedown 1")
        ri.mouse_down(0.25, 0.5, "right")
        self.assertTrue(ssh.calls[-1].endswith("xdotool mousemove 320 400 mousedown 3"))
        ri.mouse_up()
        self.assertTrue(ssh.calls[-1].endswith("xdotool mouseup 1"))
        ri.mouse_up("middle")
        self.assertTrue(ssh.calls[-1].endswith("xdotool mouseup 2"))
        ri.mouse_down("right")
        self.assertTrue(ssh.calls[-1].endswith("xdotool mousedown 3"))
        with self.assertRaises(ValueError):
            ri.mouse_down(0.5, None)  # type: ignore[arg-type]
        with self.assertRaises(ValueError):
            ri.mouse_up("side")

    def test_mouse_scroll_variants(self) -> None:
        ri, ssh = self._ri()
        prefix = build_xdotool_prefix()
        ri.mouse_scroll(0.5, 0.5, 2)
        self.assertEqual(
            ssh.calls[-1], f"{prefix}xdotool mousemove 640 400 click --repeat 2 --delay 30 4"
        )
        ri.mouse_scroll(0.5, 0.5, -1)
        self.assertTrue(ssh.calls[-1].endswith("xdotool mousemove 640 400 click 5"))
        ri.mouse_scroll(clicks=3)
        self.assertTrue(ssh.calls[-1].endswith("xdotool click --repeat 3 --delay 30 4"))
        ri.mouse_scroll(-2)
        self.assertTrue(ssh.calls[-1].endswith("xdotool click --repeat 2 --delay 30 5"))
        before = len(ssh.calls)
        ri.mouse_scroll(0)
        ri.mouse_scroll(clicks=0)
        self.assertEqual(len(ssh.calls), before)
        with self.assertRaises(ValueError):
            ri.mouse_scroll("bad")  # type: ignore[arg-type]
        with self.assertRaises(ValueError):
            ri.mouse_scroll(0.5, None, 1)  # type: ignore[arg-type]
        with self.assertRaises(ValueError):
            ri.mouse_scroll(0.5)  # type: ignore[arg-type]

    def test_keyboard_aliases_and_errors(self) -> None:
        ri, ssh = self._ri()
        prefix = build_xdotool_prefix()
        ri.keyboard_type("Привет, мир!")
        self.assertEqual(ssh.calls[-1], f"{prefix}xdotool type --delay 12 -- 'Привет, мир!'")
        ri.keyboard_type("")
        ri.keyboard_type(None)  # type: ignore[arg-type]
        self.assertTrue(ssh.calls[-1].endswith("'Привет, мир!'"))
        ri.key_press("Return")
        self.assertEqual(ssh.calls[-1], f"{prefix}xdotool key -- Return")
        ri.key_press("ctrl+shift+t")
        self.assertTrue(ssh.calls[-1].endswith("xdotool key -- ctrl+shift+t"))
        with self.assertRaises(ValueError):
            ri.key_press("")
        with self.assertRaises(ValueError):
            ri.key_press("   ")

    def test_new_methods_use_xdotool_errors(self) -> None:
        ri, ssh = self._ri()
        ssh.responses.append(CommandResult("", "", "Error: Cannot open display :0", 1))
        with self.assertRaises(DeckSSHError) as ctx:
            ri.move_mouse_rel(0.1, 0.1)
        self.assertIn("xdotool", str(ctx.exception).lower())
        self.assertIn("Cannot open display", str(ctx.exception))
        ssh.responses.append(DeckSSHError("exec failed"))
        with self.assertRaises(DeckSSHError):
            ri.keyboard_type("x")


if __name__ == "__main__":
    unittest.main()
