"""Unit-тесты core.process_tree: дерево процессов, фильтр, агрегаты."""

from __future__ import annotations

import unittest

from steamdeck_manager.core import CommandResult, ProcessInfo
from steamdeck_manager.core.process_tree import (
    ProcessNode,
    build_process_tree,
    fetch_process_tree,
    filter_tree,
    find_node,
    flatten_tree,
    tree_stats,
)
from steamdeck_manager.tests.fakes import RecordingSSH


def proc(pid: int, ppid: int, name: str = "proc", cpu: float = 0.0, mem: float = 0.0, rss: int = 0, args: str = "") -> ProcessInfo:
    return ProcessInfo(
        pid=pid,
        ppid=ppid,
        user="deck",
        cpu_percent=cpu,
        mem_percent=mem,
        rss_kb=rss,
        etimes=10,
        state="S",
        name=name,
        args=args or f"/usr/bin/{name}",
    )


class TestBuildProcessTree(unittest.TestCase):
    def test_basic_hierarchy_and_totals(self) -> None:
        procs = [
            proc(1, 0, "systemd", cpu=0.1, mem=0.1, rss=100),
            proc(100, 1, "steam", cpu=5.0, mem=2.0, rss=1000),
            proc(101, 100, "reaper", cpu=10.0, mem=1.0, rss=500),
            proc(102, 100, "steamwebhelper", cpu=2.0, mem=3.0, rss=2000),
            proc(103, 101, "game.exe", cpu=40.0, mem=10.0, rss=3000),
            proc(200, 1, "sshd", cpu=0.5, mem=0.2, rss=200),
        ]
        roots = build_process_tree(procs)
        self.assertEqual([r.pid for r in roots], [1])  # только systemd — корень
        systemd = roots[0]
        self.assertEqual(systemd.total_cpu, 57.6)
        self.assertEqual(systemd.descendants, 5)
        self.assertEqual(systemd.total_rss_kb, 6800)
        steam = find_node(roots, 100)
        self.assertIsNotNone(steam)
        assert steam is not None
        self.assertEqual([c.pid for c in steam.children], [101, 102])  # reaper (55.1) выше webhelper (2.0)
        reaper = find_node(roots, 101)
        assert reaper is not None
        self.assertEqual(reaper.depth, 2)
        self.assertEqual(reaper.total_cpu, 50.0)
        game = find_node(roots, 103)
        assert game is not None
        self.assertEqual(game.depth, 3)
        self.assertEqual(game.children, [])

    def test_orphans_become_roots(self) -> None:
        procs = [proc(10, 999, "orphan", cpu=1.0), proc(11, 10, "child", cpu=2.0)]
        roots = build_process_tree(procs)
        self.assertEqual([r.pid for r in roots], [10])
        self.assertEqual(roots[0].descendants, 1)

    def test_cycle_is_broken(self) -> None:
        procs = [proc(5, 6), proc(6, 5), proc(7, 5)]
        roots = build_process_tree(procs)
        flat = flatten_tree(roots)
        pids = [n.pid for n, _d in flat]
        self.assertEqual(sorted(pids), [5, 6, 7])
        # Никаких бесконечных циклов и дублей
        self.assertEqual(len(pids), len(set(pids)))

    def test_self_parent_and_duplicates(self) -> None:
        procs = [proc(1, 0, "init"), proc(2, 2, "self"), proc(3, 1, "a", cpu=1.0), proc(3, 1, "a", cpu=9.0)]
        roots = build_process_tree(procs)
        self.assertEqual({r.pid for r in roots}, {1, 2})
        node = find_node(roots, 3)
        assert node is not None
        self.assertEqual(node.info.cpu_percent, 9.0)  # побеждает последний дубликат

    def test_empty_and_invalid(self) -> None:
        self.assertEqual(build_process_tree([]), [])
        self.assertEqual(flatten_tree([]), [])
        self.assertEqual(tree_stats([]), {"count": 0, "cpu_percent": 0.0, "rss_kb": 0})


class TestFilterTree(unittest.TestCase):
    def setUp(self) -> None:
        self.roots = build_process_tree(
            [
                proc(1, 0, "systemd"),
                proc(100, 1, "steam", args="steam -steamdeck"),
                proc(101, 100, "reaper", args="/home/deck/Steam/reaper SteamLaunch AppId=123"),
                proc(102, 100, "steamwebhelper"),
                proc(200, 1, "sshd"),
            ]
        )

    def test_empty_query_returns_same(self) -> None:
        self.assertEqual(filter_tree(self.roots, ""), self.roots)
        self.assertEqual(filter_tree(self.roots, "   "), self.roots)

    def test_match_keeps_ancestors_and_subtree(self) -> None:
        filtered = filter_tree(self.roots, "AppId=123")
        # остаются: systemd → steam → reaper (сам матч)
        flat = [(n.pid, d) for n, d in flatten_tree(filtered)]
        self.assertEqual(flat, [(1, 0), (100, 1), (101, 2)])
        # исходное дерево не мутировано
        self.assertEqual(len(flatten_tree(self.roots)), 5)

    def test_match_parent_keeps_children(self) -> None:
        filtered = filter_tree(self.roots, "steamwebhelper")
        flat = [n.pid for n, _d in flatten_tree(filtered)]
        self.assertEqual(flat, [1, 100, 102])

    def test_match_by_pid_and_user(self) -> None:
        self.assertEqual([n.pid for n, _ in flatten_tree(filter_tree(self.roots, "200"))], [1, 200])
        self.assertEqual(len(flatten_tree(filter_tree(self.roots, "deck"))), 5)

    def test_no_match(self) -> None:
        self.assertEqual(filter_tree(self.roots, "no-such-process-xyz"), [])


class TestFetchAndStats(unittest.TestCase):
    def test_fetch_process_tree(self) -> None:
        output = (
            "  1 0 root 0.0 0.1 1000 100 S init /sbin/init\n"
            " 50 1 deck 12.5 3.0 5000 50 R game /usr/bin/game --play\n"
            " 51 50 deck 1.0 0.5 500 10 S child /usr/bin/child\n"
        )
        ssh = RecordingSSH([CommandResult("", output, "", 0)])
        roots = fetch_process_tree(ssh, limit=50)
        self.assertEqual(len(ssh.commands), 1)
        self.assertIn("head -n 50", ssh.commands[0][0])
        self.assertEqual([n.pid for n, _ in flatten_tree(roots)], [1, 50, 51])
        stats = tree_stats(roots)
        self.assertEqual(stats["count"], 3)
        self.assertEqual(stats["cpu_percent"], 13.5)
        self.assertEqual(stats["rss_kb"], 6500)

    def test_find_node_invalid(self) -> None:
        roots = build_process_tree([proc(1, 0)])
        self.assertIsNone(find_node(roots, "abc"))
        self.assertIsNone(find_node(roots, 999))

    def test_node_attributes(self) -> None:
        node = ProcessNode(info=proc(5, 1))
        self.assertEqual(node.pid, 5)
        self.assertEqual(node.ppid, 1)


if __name__ == "__main__":
    unittest.main()
