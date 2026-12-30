"""Unit-тесты журнала системы Deck (core.system_log + диалог)."""

from __future__ import annotations

import datetime
import json
import os
import shlex
import tempfile
import unittest
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from steamdeck_manager.core import CommandResult, DeckSSHError
from steamdeck_manager.core.system_log import (
    DEFAULT_LINES,
    JOURNAL_TIMEOUT,
    MAX_LINES,
    PRIORITY_NAMES,
    JournalEntry,
    JournalError,
    build_journal_command,
    fetch_journal,
    format_entries,
    format_entry,
    normalize_lines,
    normalize_priority,
    parse_journal_output,
    validate_grep,
    validate_since,
    validate_unit,
)
from steamdeck_manager.tests.fakes import RecordingSSH

TS_US = "1767171600123456"
TS_EXPECTED = datetime.datetime.fromtimestamp(1767171600).strftime("%Y-%m-%d %H:%M:%S")


def _json_line(**fields) -> str:
    return json.dumps(fields, ensure_ascii=False)


JSON_OUTPUT = "\n".join(
    [
        _json_line(
            __REALTIME_TIMESTAMP=TS_US,
            _SYSTEMD_UNIT="sshd.service",
            SYSLOG_IDENTIFIER="sshd",
            _COMM="sshd",
            PRIORITY="3",
            MESSAGE="Failed password for deck from 10.0.0.5",
        ),
        _json_line(
            __REALTIME_TIMESTAMP=TS_US,
            _SYSTEMD_UNIT="",
            SYSLOG_IDENTIFIER="",
            _COMM="kernel",
            PRIORITY="4",
            MESSAGE=list("Привет".encode("utf-8")),
        ),
    ]
)


class SystemLogCoreTests(unittest.TestCase):
    def test_validators(self) -> None:
        self.assertEqual(validate_unit(None), "")
        self.assertEqual(validate_unit(""), "")
        self.assertEqual(validate_unit("  sshd.service  "), "sshd.service")
        for good in ("systemd-networkd.service", "user@1000.service", "docker", "foo\\x2dbar.service"):
            self.assertEqual(validate_unit(good), good)
        for bad in ("sshd; rm -rf /", "a b", "a|b", "a\nb", "x" * 129, 123, "unit'name"):
            with self.assertRaises(JournalError, msg=repr(bad)):
                validate_unit(bad)

        self.assertEqual(normalize_priority(None), "")
        self.assertEqual(normalize_priority(""), "")
        self.assertEqual(normalize_priority("all"), "")
        self.assertEqual(normalize_priority("err"), "3")
        self.assertEqual(normalize_priority(" ERROR "), "3")
        self.assertEqual(normalize_priority("warning"), "4")
        self.assertEqual(normalize_priority("warn"), "4")
        self.assertEqual(normalize_priority("info"), "6")
        self.assertEqual(normalize_priority("debug"), "7")
        self.assertEqual(normalize_priority("3"), "3")
        self.assertEqual(normalize_priority(4), "4")
        for bad in ("verbose", "5x", True, [], "err;ls"):
            with self.assertRaises(JournalError, msg=repr(bad)):
                normalize_priority(bad)

        self.assertEqual(validate_since(None), "")
        self.assertEqual(validate_since(""), "")
        for good in ("-1h", "-24h", "-7d", "-30min", "-1w", "-90s", "-5m", "today", "Yesterday"):
            self.assertEqual(validate_since(good), good.strip().lower())
        for good in ("2026-12-31", "2026-12-31 10:00", "2026-12-31T10:00:00"):
            self.assertEqual(validate_since(good), good)
        for bad in ("1h", "--1h", "-1h; rm -rf /", "; ls", "last week", "-1y", "2026/12/31", "2026-12-31\n", 123):
            with self.assertRaises(JournalError, msg=repr(bad)):
                validate_since(bad)

        self.assertEqual(normalize_lines(200), 200)
        self.assertEqual(normalize_lines("50"), 50)
        self.assertEqual(normalize_lines(MAX_LINES), MAX_LINES)
        self.assertEqual(normalize_lines(MAX_LINES + 5000), MAX_LINES)
        self.assertEqual(normalize_lines(10 ** 100), MAX_LINES)
        for bad in (0, -1, "abc", None, True, [], float("nan"), float("inf")):
            with self.assertRaises(JournalError, msg=repr(bad)):
                normalize_lines(bad)

        self.assertEqual(validate_grep(None), "")
        self.assertEqual(validate_grep("   "), "")
        self.assertEqual(validate_grep("  Failed password  "), "Failed password")
        self.assertEqual(validate_grep("a'b; rm -rf /"), "a'b; rm -rf /")
        for bad in ("a\nb", "a\rb", "a\x00b", 123):
            with self.assertRaises(JournalError, msg=repr(bad)):
                validate_grep(bad)

    def test_build_command(self) -> None:
        cmd = build_journal_command()
        self.assertIn("journalctl", cmd)
        self.assertIn("--no-pager", cmd)
        self.assertIn(" -q ", cmd)
        self.assertIn("-o json", cmd)
        self.assertIn("--output-fields=", cmd)
        self.assertIn(f"-n {DEFAULT_LINES}", cmd)
        self.assertIn("2>/dev/null", cmd)
        self.assertNotIn(" -u ", cmd)
        self.assertNotIn(" -p ", cmd)
        self.assertNotIn("--since", cmd)
        self.assertNotIn("| grep", cmd)
        self.assertNotIn("--user", cmd)
        self.assertNotIn(" -b", cmd)

        full = build_journal_command(
            unit="sshd.service",
            priority="err",
            since="-24h",
            lines=500,
            grep="Failed password",
        )
        self.assertIn("-u sshd.service", full)
        self.assertIn("-p 3", full)
        self.assertIn("--since -24h", full)
        self.assertIn("-n 500", full)
        self.assertIn("2>/dev/null | grep -i -F -- 'Failed password'", full)
        tokens = shlex.split(full)
        self.assertEqual(tokens[tokens.index("--") + 1], "Failed password")
        self.assertIn("|", tokens)
        self.assertIn("2>/dev/null", tokens)

        user_boot = build_journal_command(user=True, boot=True, priority="warning")
        self.assertIn("--user", user_boot)
        self.assertIn(" -b", user_boot)
        self.assertIn("-p 4", user_boot)
        self.assertIn("--since yesterday", build_journal_command(since="yesterday"))
        self.assertIn("-n 200", build_journal_command(lines=5000))
        self.assertIn("--since today", build_journal_command(since="today"))
        dated = build_journal_command(since="2026-12-31 10:00")
        self.assertIn("--since '2026-12-31 10:00'", dated)
        self.assertEqual(shlex.split(dated)[shlex.split(dated).index("--since") + 1], "2026-12-31 10:00")

        # опасная подстрока остаётся одним экранированным аргументом grep
        dangerous = "x'; rm -rf / # $(id)"
        cmd_d = build_journal_command(grep=dangerous)
        self.assertIn("| grep -i -F -- ", cmd_d)
        tokens_d = shlex.split(cmd_d)
        idx = tokens_d.index("--")
        self.assertEqual(tokens_d[idx + 1], dangerous)
        self.assertEqual(len(tokens_d), idx + 2)

        # невалидные фильтры — ошибка до сборки команды
        for kwargs in (
            {"unit": "sshd; ls"},
            {"priority": "loud"},
            {"since": "-1h; reboot"},
            {"lines": 0},
            {"grep": "bad\nline"},
        ):
            with self.assertRaises(JournalError, msg=repr(kwargs)):
                build_journal_command(**kwargs)

    def test_parse_json_output(self) -> None:
        entries = parse_journal_output(JSON_OUTPUT)
        self.assertEqual(len(entries), 2)
        first, second = entries
        self.assertIsInstance(first, JournalEntry)
        self.assertEqual(first.timestamp, TS_EXPECTED)
        self.assertEqual(first.unit, "sshd.service")
        self.assertEqual(first.priority, "err")
        self.assertEqual(first.message, "Failed password for deck from 10.0.0.5")
        self.assertEqual(first.raw, JSON_OUTPUT.splitlines()[0])
        self.assertEqual(second.timestamp, TS_EXPECTED)
        self.assertEqual(second.unit, "kernel")
        self.assertEqual(second.priority, "warning")
        self.assertEqual(second.message, "Привет")
        self.assertEqual(PRIORITY_NAMES["3"], "err")

        # приоритеты и fallback полей
        line = _json_line(
            __REALTIME_TIMESTAMP=TS_US,
            _COMM="myapp",
            PRIORITY="6",
            MESSAGE="hello",
            SYSLOG_IDENTIFIER="ignored-because-unit-wins",
        )
        entry = parse_journal_output(line)[0]
        self.assertEqual(entry.unit, "ignored-because-unit-wins")
        self.assertEqual(entry.priority, "info")
        line2 = _json_line(__REALTIME_TIMESTAMP=TS_US, _COMM="myapp", PRIORITY="0", MESSAGE="boom")
        entry2 = parse_journal_output(line2)[0]
        self.assertEqual(entry2.unit, "myapp")
        self.assertEqual(entry2.priority, "emerg")
        # неизвестный приоритет сохраняется как есть
        entry3 = parse_journal_output(
            _json_line(PRIORITY="9", MESSAGE="x", _COMM="c")
        )[0]
        self.assertEqual(entry3.priority, "9")
        self.assertEqual(entry3.timestamp, "")
        # битый timestamp и отсутствующее сообщение
        entry4 = parse_journal_output(
            _json_line(__REALTIME_TIMESTAMP="not-a-number", MESSAGE=None, _COMM="c")
        )[0]
        self.assertEqual(entry4.timestamp, "not-a-number")
        self.assertEqual(entry4.message, "")
        # битый JSON и не-journal JSON — plain fallback без исключений
        broken = parse_journal_output('{"MESSAGE": "unterminated')[0]
        self.assertEqual(broken.message, '{"MESSAGE": "unterminated')
        other = parse_journal_output('{"foo": "bar"}')[0]
        self.assertEqual(other.message, '{"foo": "bar"}')

    def test_parse_plain_fallback(self) -> None:
        text = "\r\n".join(
            [
                "-- Logs begin at Thu 2026-12-31 00:00:00 MSK. --",
                "2026-12-31T10:15:30+0300 deck steam[1234]: Starting Steam",
                "2026-12-31T10:15:31+0300 deck kernel: [ 1.234] init",
                "    at stack frame one",
                "Dec 31 10:15:32 deck sshd[42]: Accepted publickey for deck",
                "-- No entries --",
                "garbage line without format",
                "",
            ]
        )
        entries = parse_journal_output(text)
        self.assertEqual(len(entries), 4)
        e0, e1, e2, e3 = entries
        self.assertEqual(e0.timestamp, "2026-12-31T10:15:30+0300")
        self.assertEqual(e0.unit, "steam")
        self.assertEqual(e0.priority, "")
        self.assertEqual(e0.message, "Starting Steam")
        self.assertEqual(e1.unit, "kernel")
        self.assertEqual(e1.message, "[ 1.234] init\nat stack frame one")
        self.assertIn("at stack frame one", e1.raw)
        self.assertEqual(e2.timestamp, "Dec 31 10:15:32")
        self.assertEqual(e2.unit, "sshd")
        self.assertEqual(e2.message, "Accepted publickey for deck")
        self.assertEqual(e3.timestamp, "")
        self.assertEqual(e3.unit, "")
        self.assertEqual(e3.message, "garbage line without format")
        self.assertEqual(e3.raw, "garbage line without format")

        # смешанный вывод: JSON + plain + продолжение
        mixed = JSON_OUTPUT + "\n2026-12-31T10:15:30+0300 deck sshd[7]: plain line\n  continuation\n"
        mixed_entries = parse_journal_output(mixed)
        self.assertEqual(len(mixed_entries), 3)
        self.assertEqual(mixed_entries[2].message, "plain line\ncontinuation")

        # fail-safe на пустых/нестроковых значениях
        for raw in ("", None, 123, b"bytes", []):
            self.assertEqual(parse_journal_output(raw), [])  # type: ignore[arg-type]
        # строка-продолжение без предыдущей записи не роняется
        lone_cont = parse_journal_output("   indented line")
        self.assertEqual(len(lone_cont), 1)
        self.assertEqual(lone_cont[0].message, "indented line")

    def test_format_entry(self) -> None:
        structured = JournalEntry(
            timestamp="2026-12-31 10:15:30",
            unit="sshd",
            priority="err",
            message="Failed password",
        )
        self.assertEqual(
            format_entry(structured),
            "2026-12-31 10:15:30 [err] sshd: Failed password",
        )
        plain = JournalEntry(message="garbage line")
        self.assertEqual(format_entry(plain), "garbage line")
        no_ts = JournalEntry(unit="sshd", message="hello")
        self.assertEqual(format_entry(no_ts), "sshd: hello")
        only_ts = JournalEntry(timestamp="2026-12-31 10:15:30")
        self.assertEqual(format_entry(only_ts), "2026-12-31 10:15:30")
        raw_only = JournalEntry(raw="raw text")
        self.assertEqual(format_entry(raw_only), "raw text")
        self.assertEqual(
            format_entries([structured, plain]),
            "2026-12-31 10:15:30 [err] sshd: Failed password\ngarbage line",
        )
        self.assertEqual(format_entries([]), "")

    def test_fetch_journal(self) -> None:
        ssh = RecordingSSH([CommandResult("cmd", JSON_OUTPUT, "", 0)])
        entries = fetch_journal(
            ssh,
            unit="sshd.service",
            priority="err",
            since="-1h",
            lines=50,
            grep="Failed",
        )
        self.assertEqual(len(ssh.commands), 1)
        command, timeout, stdin_text = ssh.commands[0]
        self.assertEqual(
            command,
            build_journal_command(
                unit="sshd.service", priority="err", since="-1h", lines=50, grep="Failed"
            ),
        )
        self.assertEqual(timeout, JOURNAL_TIMEOUT)
        self.assertIsNone(stdin_text)
        self.assertEqual(len(entries), 2)
        self.assertEqual(entries[0].unit, "sshd.service")

        # grep без совпадений: journalctl|grep вернул код 1 и пустой stdout → []
        ssh_empty = RecordingSSH([CommandResult("cmd", "", "", 1)])
        self.assertEqual(fetch_journal(ssh_empty, grep="nomatch"), [])

        # ошибки валидации — до SSH-вызова
        ssh_bad = RecordingSSH()
        for kwargs in (
            {"unit": "bad unit; id"},
            {"priority": "verbose"},
            {"since": "1h"},
            {"lines": 0},
            {"grep": "a\nb"},
        ):
            with self.assertRaises(JournalError, msg=repr(kwargs)):
                fetch_journal(ssh_bad, **kwargs)
        self.assertEqual(ssh_bad.commands, [])

        ssh_err = RecordingSSH([DeckSSHError("timeout")])
        with self.assertRaises(DeckSSHError):
            fetch_journal(ssh_err)


class JournalDialogTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        try:
            from PySide6.QtWidgets import QApplication
        except Exception as exc:  # pragma: no cover
            raise unittest.SkipTest(f"PySide6 недоступен: {exc}")
        cls.app = QApplication.instance() or QApplication(["deckdeck-journal-test"])

    def _host(self):
        import types

        calls = []

        def run_remote(name, fn, on_ok=None, on_err=None, auto_reconnect=True, use_lock=True):
            calls.append({"name": name, "fn": fn, "on_ok": on_ok, "on_err": on_err})

        host = types.SimpleNamespace(
            connected=True,
            status={},
            run_remote=run_remote,
            confirm=mock.Mock(return_value=True),
            current_sudo_password=mock.Mock(return_value=None),
            set_status=mock.Mock(),
            notify=mock.Mock(),
            msg_info=mock.Mock(),
            msg_error=mock.Mock(),
            require_connection=mock.Mock(return_value=True),
            _calls=calls,
        )
        return host

    def _expected_text(self) -> str:
        return (
            f"{TS_EXPECTED} [err] sshd.service: Failed password for deck from 10.0.0.5\n"
            f"{TS_EXPECTED} [warning] kernel: Привет"
        )

    def _load_entries(self, dlg, host):
        call = host._calls[-1]
        self.assertEqual(call["name"], "system-journal")
        ssh = RecordingSSH([CommandResult("cmd", JSON_OUTPUT, "", 0)])
        entries = call["fn"](ssh, None)
        call["on_ok"](entries)
        return call, ssh

    def test_initial_load_and_render(self) -> None:
        from steamdeck_manager.gui.journal_dialog import JournalDialog

        host = self._host()
        dlg = JournalDialog(None, host)
        self.addCleanup(dlg.deleteLater)
        self.assertEqual(len(host._calls), 1)
        self.assertEqual(host._calls[0]["name"], "system-journal")
        self.assertTrue(dlg._busy)
        self.assertFalse(dlg.btn_refresh.isEnabled())
        self.assertFalse(dlg.unit_edit.isEnabled())
        self.assertTrue(dlg.progress.isVisibleTo(dlg))
        self.assertFalse(dlg.btn_copy.isEnabled())
        self.assertFalse(dlg.btn_save.isEnabled())

        call, ssh = self._load_entries(dlg, host)
        self.assertEqual(ssh.commands[0][1], 30.0)
        self.assertIsNone(ssh.commands[0][2])
        self.assertIn(f"-n {DEFAULT_LINES}", ssh.commands[0][0])
        self.assertIn("--since -24h", ssh.commands[0][0])
        self.assertFalse(dlg._busy)
        self.assertTrue(dlg.btn_refresh.isEnabled())
        self.assertTrue(dlg.unit_edit.isEnabled())
        self.assertFalse(dlg.progress.isVisibleTo(dlg))
        self.assertEqual(dlg.log_view.toPlainText(), self._expected_text())
        self.assertEqual(dlg._log_text, self._expected_text())
        self.assertIn("Записей: 2", dlg.status_label.text())
        self.assertTrue(dlg.btn_copy.isEnabled())
        self.assertTrue(dlg.btn_save.isEnabled())

    def test_filters_build_command(self) -> None:
        from steamdeck_manager.gui.journal_dialog import JournalDialog

        host = self._host()
        dlg = JournalDialog(None, host)
        self.addCleanup(dlg.deleteLater)
        self._load_entries(dlg, host)
        host._calls.clear()

        dlg.unit_edit.setText("sshd.service")
        dlg.grep_edit.setText("Failed password")
        dlg.level_combo.setCurrentIndex(1)  # err
        dlg.period_combo.setCurrentIndex(0)  # -1h
        dlg.lines_combo.setCurrentIndex(2)  # 500
        dlg._refresh()
        self.assertEqual(len(host._calls), 1)
        self.assertTrue(dlg._busy)
        call = host._calls[-1]
        self.assertEqual(call["name"], "system-journal")
        ssh = RecordingSSH([CommandResult("cmd", JSON_OUTPUT, "", 0)])
        entries = call["fn"](ssh, None)
        cmd = ssh.commands[0][0]
        self.assertIn("-u sshd.service", cmd)
        self.assertIn("-p 3", cmd)
        self.assertIn("--since -1h", cmd)
        self.assertIn("-n 500", cmd)
        self.assertIn("| grep -i -F -- 'Failed password'", cmd)
        call["on_ok"](entries)
        self.assertFalse(dlg._busy)

        # невалидный фильтр — без SSH-вызова, понятная ошибка в статусе
        host._calls.clear()
        dlg.unit_edit.setText("bad unit; rm -rf /")
        dlg._refresh()
        self.assertEqual(host._calls, [])
        self.assertFalse(dlg._busy)
        self.assertIn("Некорректное имя службы", dlg.status_label.text())

    def test_empty_result_and_error_keep_old_log(self) -> None:
        from steamdeck_manager.gui.journal_dialog import JournalDialog

        host = self._host()
        dlg = JournalDialog(None, host)
        self.addCleanup(dlg.deleteLater)
        self._load_entries(dlg, host)
        old_text = dlg.log_view.toPlainText()
        host._calls.clear()

        # пустой результат
        dlg._refresh()
        call = host._calls[-1]
        ssh = RecordingSSH([CommandResult("cmd", "", "", 1)])
        call["on_ok"](call["fn"](ssh, None))
        self.assertFalse(dlg._busy)
        self.assertEqual(dlg.log_view.toPlainText(), "")
        self.assertEqual(dlg._log_text, "")
        self.assertIn("Записей не найдено", dlg.log_view.placeholderText())
        self.assertIn("записей нет", dlg.status_label.text())
        self.assertFalse(dlg.btn_copy.isEnabled())
        self.assertFalse(dlg.btn_save.isEnabled())

        # ошибка после успешной загрузки: старый лог сохраняется
        dlg._refresh()
        call = host._calls[-1]
        call["on_ok"](parse_journal_output(JSON_OUTPUT))
        self.assertEqual(dlg.log_view.toPlainText(), old_text)
        host._calls.clear()
        dlg._refresh()
        call = host._calls[-1]
        call["on_err"]("ssh down")
        self.assertFalse(dlg._busy)
        self.assertIn("Не удалось получить журнал", dlg.status_label.text())
        self.assertIn("ssh down", dlg.status_label.toolTip())
        self.assertEqual(dlg.log_view.toPlainText(), old_text)
        self.assertTrue(dlg.btn_refresh.isEnabled())
        self.assertFalse(dlg.progress.isVisibleTo(dlg))
        self.assertTrue(dlg.btn_copy.isEnabled())

    def test_copy_and_save(self) -> None:
        from steamdeck_manager.gui import journal_dialog as jd

        host = self._host()
        dlg = jd.JournalDialog(None, host)
        self.addCleanup(dlg.deleteLater)
        self._load_entries(dlg, host)
        expected = self._expected_text()

        fake_clipboard = mock.Mock()
        with mock.patch.object(jd.QApplication, "clipboard", return_value=fake_clipboard):
            dlg._copy()
        fake_clipboard.setText.assert_called_once_with(expected)
        self.assertIn("скопирован", dlg.status_label.text().lower())

        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "journal.log")
            with mock.patch.object(jd.QFileDialog, "getSaveFileName", return_value=(path, "")) as save_dlg:
                dlg._save()
            save_dlg.assert_called_once()
            self.assertTrue(os.path.isfile(path))
            with open(path, "r", encoding="utf-8") as fh:
                content = fh.read()
            self.assertEqual(content, expected + "\n")
            self.assertIn("сохранён", dlg.status_label.text())
            # отмена диалога сохранения ничего не пишет
            with mock.patch.object(jd.QFileDialog, "getSaveFileName", return_value=("", "")):
                dlg._save()
            # ошибка записи
            bad_path = os.path.join(tmp, "no-such-dir", "journal.log")
            with mock.patch.object(jd.QFileDialog, "getSaveFileName", return_value=(bad_path, "")):
                dlg._save()
            host.msg_error.assert_called_once()
            self.assertIn("Не удалось сохранить журнал", dlg.status_label.text())

        # пустой журнал: копирование/сохранение не выполняются
        dlg._entries = []
        dlg._set_log_text("")
        dlg._render_state()
        fake_clipboard2 = mock.Mock()
        with mock.patch.object(jd.QApplication, "clipboard", return_value=fake_clipboard2):
            dlg._copy()
        fake_clipboard2.setText.assert_not_called()
        self.assertIn("нечего копировать", dlg.status_label.text())
        with mock.patch.object(jd.QFileDialog, "getSaveFileName") as save_dlg2:
            dlg._save()
        save_dlg2.assert_not_called()
        self.assertIn("нечего сохранять", dlg.status_label.text())

    def test_disconnected_and_connection_loss(self) -> None:
        from steamdeck_manager.gui.journal_dialog import JournalDialog

        host = self._host()
        host.connected = False
        dlg = JournalDialog(None, host)
        self.addCleanup(dlg.deleteLater)
        self.assertEqual(host._calls, [])
        self.assertIn("Нет подключения", dlg.status_label.text())
        self.assertFalse(dlg.btn_refresh.isEnabled())
        self.assertFalse(dlg.unit_edit.isEnabled())
        self.assertFalse(dlg.btn_copy.isEnabled())
        self.assertFalse(dlg.btn_save.isEnabled())
        self.assertIn("Нет подключения", dlg.log_view.placeholderText())

        # потеря связи во время загрузки
        host2 = self._host()
        dlg2 = JournalDialog(None, host2)
        self.addCleanup(dlg2.deleteLater)
        self.assertTrue(dlg2._busy)
        host2.connected = False
        dlg2._on_conn_tick()
        self.assertFalse(dlg2._busy)
        self.assertIn("потеряно", dlg2.status_label.text())
        self.assertFalse(dlg2.progress.isVisibleTo(dlg2))
        self.assertFalse(dlg2.btn_refresh.isEnabled())
        # переподключение запускает загрузку заново
        host2._calls.clear()
        host2.connected = True
        dlg2._on_conn_tick()
        self.assertEqual(host2._calls[-1]["name"], "system-journal")
        self.assertTrue(dlg2._busy)


if __name__ == "__main__":
    unittest.main()
