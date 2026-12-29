"""Unit-тесты core.processes: парсер ps, список процессов, kill."""

from __future__ import annotations

import unittest

from steamdeck_manager.core import CommandResult, DeckSSHError, ProcessInfo, ProcessManager, parse_ps_output
from steamdeck_manager.core.processes import build_ps_command
from steamdeck_manager.tests.fakes import RecordingSSH

PS_SAMPLE = "\n".join(
    [
        "  PID  PPID USER     %CPU %MEM   RSS ETIMES STAT COMMAND         COMMAND",
        " 1234     1 deck     12.5  3.2 123456   3600 Sl   /usr/bin/plasmashell --replace",
        "  567     1 root      0.0  0.1   2345    100 Ss   /sbin/init splash",
        " 2222  1234 deck     55.0  0.5  10000     50 R+   Web Content --type=renderer",
        "",
        " 7777  2222 deck      1.0  0.0   1024      5 S    python3 /home/deck/script.py --flag",
        "garbage line without enough fields",
    ]
)


class TestParsePsOutput(unittest.TestCase):
    def test_sample(self) -> None:
        processes = parse_ps_output(PS_SAMPLE)
        self.assertEqual([p.pid for p in processes], [1234, 567, 2222, 7777])
        first = processes[0]
        self.assertIsInstance(first, ProcessInfo)
        self.assertEqual(first.pid, 1234)
        self.assertEqual(first.ppid, 1)
        self.assertEqual(first.user, "deck")
        self.assertEqual(first.cpu_percent, 12.5)
        self.assertEqual(first.mem_percent, 3.2)
        self.assertEqual(first.rss_kb, 123456)
        self.assertEqual(first.etimes, 3600)
        self.assertEqual(first.state, "Sl")
        self.assertEqual(first.name, "/usr/bin/plasmashell")
        self.assertEqual(first.args, "--replace")

        second = processes[1]
        self.assertEqual(second.name, "/sbin/init")
        self.assertEqual(second.args, "splash")
        self.assertEqual(second.state, "Ss")

    def test_comm_with_space_and_args_takes_rest(self) -> None:
        # split(None, 9): comm="Web", остаток строки уходит в args
        process = parse_ps_output(PS_SAMPLE)[2]
        self.assertEqual(process.pid, 2222)
        self.assertEqual(process.ppid, 1234)
        self.assertEqual(process.cpu_percent, 55.0)
        self.assertEqual(process.name, "Web")
        self.assertEqual(process.args, "Content --type=renderer")

        single = parse_ps_output(
            "  10   1 deck 0.0 0.1 500 10 S my process --with args and spaces"
        )[0]
        self.assertEqual(single.name, "my")
        self.assertEqual(single.args, "process --with args and spaces")

    def test_args_preserve_spaces_and_flags(self) -> None:
        process = parse_ps_output(PS_SAMPLE)[3]
        self.assertEqual(process.name, "python3")
        self.assertEqual(process.args, "/home/deck/script.py --flag")
        self.assertEqual(process.etimes, 5)
        self.assertEqual(process.rss_kb, 1024)

    def test_zero_and_negative_values(self) -> None:
        text = "\n".join(
            [
                "  100     0 deck       0.0   0.0     0      0 S    idle-zero",
                "  101     1 deck      -1.5  -0.2  -500     -5 S    negative-values",
                "  102    -7 deck       -   -   -   -   R    dashes-as-values",
            ]
        )
        processes = parse_ps_output(text)
        self.assertEqual(len(processes), 3)

        zero = processes[0]
        self.assertEqual(zero.ppid, 0)
        self.assertEqual(zero.cpu_percent, 0.0)
        self.assertEqual(zero.mem_percent, 0.0)
        self.assertEqual(zero.rss_kb, 0)
        self.assertEqual(zero.etimes, 0)
        self.assertEqual(zero.args, "")

        negative = processes[1]
        self.assertEqual(negative.cpu_percent, 0.0)
        self.assertEqual(negative.mem_percent, 0.0)
        self.assertEqual(negative.rss_kb, 0)
        self.assertEqual(negative.etimes, 0)

        dashes = processes[2]
        self.assertEqual(dashes.ppid, 0)  # отрицательный ppid → 0
        self.assertEqual(dashes.cpu_percent, 0.0)
        self.assertEqual(dashes.mem_percent, 0.0)
        self.assertEqual(dashes.rss_kb, 0)
        self.assertEqual(dashes.etimes, 0)
        self.assertEqual(dashes.state, "R")
        self.assertEqual(dashes.args, "")

    def test_empty_and_garbage(self) -> None:
        self.assertEqual(parse_ps_output(""), [])
        self.assertEqual(parse_ps_output("   \n\n"), [])
        self.assertEqual(parse_ps_output("PID PPID USER %CPU %MEM RSS ETIMES STAT COMMAND COMMAND\n"), [])
        self.assertEqual(parse_ps_output("not a process line"), [])
        # Строка без args (9 полей) допустима
        one = parse_ps_output("  42     1 root 0.0 0.0 100 10 S kthreadd")
        self.assertEqual(len(one), 1)
        self.assertEqual(one[0].name, "kthreadd")
        self.assertEqual(one[0].args, "")

    def test_crlf(self) -> None:
        processes = parse_ps_output("  42     1 root 0.0 0.0 100 10 S kthreadd\r\n")
        self.assertEqual(len(processes), 1)
        self.assertEqual(processes[0].state, "S")
        self.assertEqual(processes[0].args, "")


class TestProcessManager(unittest.TestCase):
    def test_build_ps_command(self) -> None:
        self.assertEqual(
            build_ps_command(300),
            "LC_ALL=C ps -eo pid,ppid,user,pcpu,pmem,rss,etimes,stat,comm,args "
            "--sort=-pcpu --no-headers | head -n 300",
        )
        self.assertIn("head -n 42", build_ps_command(42))

    def test_list_processes(self) -> None:
        ssh = RecordingSSH([CommandResult("", PS_SAMPLE, "", 0)])
        processes = ProcessManager(ssh).list_processes()  # type: ignore[arg-type]
        self.assertEqual([p.pid for p in processes], [1234, 567, 2222, 7777])
        self.assertEqual(ssh.calls, [build_ps_command(300)])
        self.assertEqual(ssh.commands[0][1], 20.0)

        ssh = RecordingSSH([CommandResult("", PS_SAMPLE, "", 0)])
        ProcessManager(ssh).list_processes(limit=5)  # type: ignore[arg-type]
        self.assertEqual(ssh.calls, [build_ps_command(5)])

    def test_list_processes_empty_and_limit_zero(self) -> None:
        ssh = RecordingSSH()
        self.assertEqual(ProcessManager(ssh).list_processes(0), [])  # type: ignore[arg-type]
        self.assertEqual(ProcessManager(ssh).list_processes(-1), [])  # type: ignore[arg-type]
        self.assertEqual(ssh.commands, [])

        ssh = RecordingSSH([CommandResult("", "", "", 0)])
        self.assertEqual(ProcessManager(ssh).list_processes(), [])  # type: ignore[arg-type]

    def test_kill(self) -> None:
        ssh = RecordingSSH(
            [
                CommandResult("kill -TERM 1234", "", "", 0),
                CommandResult("kill -KILL 1234", "", "Operation not permitted", 1),
            ]
        )
        manager = ProcessManager(ssh)  # type: ignore[arg-type]
        ok = manager.kill(1234)
        self.assertTrue(ok.ok)
        self.assertEqual(ok.command, "kill -TERM 1234")

        failed = manager.kill(1234, force=True)
        self.assertFalse(failed.ok)
        self.assertEqual(failed.exit_code, 1)
        self.assertEqual(failed.stderr, "Operation not permitted")
        self.assertEqual(failed.command, "kill -KILL 1234")

        self.assertEqual(ssh.calls, ["kill -TERM 1234", "kill -KILL 1234"])
        self.assertEqual(ssh.commands[0][1], 10.0)

        # PID строкой из GUI тоже принимается
        ssh2 = RecordingSSH()
        ProcessManager(ssh2).kill("4321")  # type: ignore[arg-type]
        self.assertEqual(ssh2.calls, ["kill -TERM 4321"])

    def test_kill_rejects_bad_pid(self) -> None:
        for bad in (1, 0, -5, True, "abc", "", None):
            ssh = RecordingSSH()
            with self.subTest(bad=bad):
                with self.assertRaises(DeckSSHError):
                    ProcessManager(ssh).kill(bad)  # type: ignore[arg-type]
                self.assertEqual(ssh.commands, [])


if __name__ == "__main__":
    unittest.main()
