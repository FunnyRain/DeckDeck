"""Дерево процессов Steam Deck: иерархия PID → дочерние процессы.

Строится из плоского списка :class:`ProcessInfo` (``ps``), который возвращает
:class:`ProcessManager`. Устойчиво к циклам (битый ``ppid``), дубликатам PID,
сиротам и отсутствующим родителям (они становятся корнями).

Публичный API:
    * :class:`ProcessNode` — узел дерева с суммарными CPU/памятью поддерева;
    * :func:`build_process_tree` — плоский список → лес процессов;
    * :func:`flatten_tree` — обход дерева в порядке «родитель → дети» с глубиной;
    * :func:`filter_tree` — поиск по дереву с сохранением контекста (предков);
    * :func:`find_node` — найти узел по PID;
    * :func:`tree_stats` — сводка по лесу (процессы, CPU, память);
    * :func:`fetch_process_tree` — получить дерево через SSH.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Iterable, Optional

from .processes import ProcessInfo, ProcessManager

__all__ = [
    "ProcessNode",
    "build_process_tree",
    "flatten_tree",
    "filter_tree",
    "find_node",
    "tree_stats",
    "fetch_process_tree",
]


@dataclass
class ProcessNode:
    """Узел дерева процессов: процесс + дети + агрегаты поддерева."""

    info: ProcessInfo
    children: list["ProcessNode"] = field(default_factory=list)
    depth: int = 0
    total_cpu: float = 0.0
    total_rss_kb: int = 0
    total_mem_percent: float = 0.0
    descendants: int = 0

    @property
    def pid(self) -> int:
        return int(self.info.pid)

    @property
    def ppid(self) -> int:
        return int(self.info.ppid)


def _normalize_processes(processes: Iterable[ProcessInfo]) -> list[ProcessInfo]:
    """Убрать дубликаты PID (побеждает последний) и некорректные записи."""
    by_pid: dict[int, ProcessInfo] = {}
    order: list[int] = []
    for proc in processes or []:
        try:
            pid = int(proc.pid)
        except (TypeError, ValueError, AttributeError):
            continue
        if pid <= 0:
            continue
        if pid not in by_pid:
            order.append(pid)
        by_pid[pid] = proc
    return [by_pid[pid] for pid in order]


def _aggregate(node: ProcessNode) -> None:
    """Пересчитать агрегаты поддерева (итеративно, без риска рекурсии)."""
    stack: list[tuple[ProcessNode, bool]] = [(node, False)]
    while stack:
        current, expanded = stack.pop()
        if expanded:
            cpu = max(0.0, float(current.info.cpu_percent or 0.0))
            mem = max(0.0, float(current.info.mem_percent or 0.0))
            rss = max(0, int(current.info.rss_kb or 0))
            count = 0
            for child in current.children:
                cpu += child.total_cpu
                mem += child.total_mem_percent
                rss += child.total_rss_kb
                count += 1 + child.descendants
            current.total_cpu = round(cpu, 4)
            current.total_mem_percent = round(mem, 4)
            current.total_rss_kb = rss
            current.descendants = count
            continue
        stack.append((current, True))
        for child in current.children:
            stack.append((child, False))


def build_process_tree(processes: Iterable[ProcessInfo]) -> list[ProcessNode]:
    """Построить лес процессов из плоского списка.

    Корни — процессы, чей ``ppid`` отсутствует среди известных PID (или
    ``ppid <= 0``, или ``ppid == pid``). Циклы (A→B→A) разрываются: узлы
    цикла, недостижимые из корней, поднимаются в корни. Дети сортируются по
    убыванию суммарного CPU поддерева, затем по PID.
    """
    items = _normalize_processes(processes)
    nodes: dict[int, ProcessNode] = {int(p.pid): ProcessNode(info=p) for p in items}
    roots: list[ProcessNode] = []
    for proc in items:
        node = nodes[int(proc.pid)]
        ppid = int(proc.ppid or 0)
        parent = nodes.get(ppid) if ppid > 0 and ppid != node.pid else None
        if parent is None:
            roots.append(node)
        else:
            parent.children.append(node)

    # Разорвать циклы и посчитать глубину: обход из корней, повторно
    # встреченные узлы (циклы) отрезаются от родителя.
    cleaned: set[int] = set()

    def prune(node: ProcessNode, depth: int, seen: set[int]) -> bool:
        if node.pid in seen:
            return False
        seen.add(node.pid)
        cleaned.add(node.pid)
        node.depth = depth
        kept: list[ProcessNode] = []
        for child in node.children:
            if prune(child, depth + 1, seen):
                kept.append(child)
        node.children = kept
        return True

    for root in roots:
        prune(root, 0, set())

    unreachable = [node for pid, node in nodes.items() if pid not in cleaned]
    while unreachable:
        start = min(unreachable, key=lambda n: n.pid)
        # Отрезать ребро от родителя в цикле и сделать узел корнем.
        parent = nodes.get(start.ppid)
        if parent is not None:
            parent.children = [c for c in parent.children if c is not start]
        roots.append(start)
        prune(start, 0, set())
        unreachable = [node for node in unreachable if node.pid not in cleaned]

    for root in roots:
        _aggregate(root)
        _sort_children(root)
    roots.sort(key=lambda n: (-n.total_cpu, n.pid))
    return roots


def _sort_children(node: ProcessNode) -> None:
    node.children.sort(key=lambda n: (-n.total_cpu, -n.total_rss_kb, n.pid))
    for child in node.children:
        _sort_children(child)


def flatten_tree(roots: Iterable[ProcessNode]) -> list[tuple[ProcessNode, int]]:
    """Развернуть лес в список ``(узел, глубина)`` (родитель раньше детей)."""
    result: list[tuple[ProcessNode, int]] = []
    for root in roots or []:
        stack: list[tuple[ProcessNode, int]] = [(root, 0)]
        while stack:
            node, depth = stack.pop()
            result.append((node, depth))
            for child in reversed(node.children):
                stack.append((child, depth + 1))
    return result


def _matches(node: ProcessNode, query: str) -> bool:
    info = node.info
    hay = f"{info.pid}\n{info.ppid}\n{info.name}\n{info.args}\n{info.user}".casefold()
    return query in hay


def _clone_subtree(node: ProcessNode) -> ProcessNode:
    clone = ProcessNode(
        info=node.info,
        children=[_clone_subtree(c) for c in node.children],
        depth=node.depth,
        total_cpu=node.total_cpu,
        total_rss_kb=node.total_rss_kb,
        total_mem_percent=node.total_mem_percent,
        descendants=node.descendants,
    )
    return clone


def filter_tree(roots: Iterable[ProcessNode], query: str) -> list[ProcessNode]:
    """Отфильтровать дерево по строке поиска.

    Узел остаётся, если совпал сам процесс (тогда сохраняется всё его
    поддерево) или если совпал хотя бы один из его потомков (тогда узел
    остаётся как контекст-предок). Пустой запрос возвращает дерево как есть.
    """
    text = str(query or "").strip().casefold()
    roots_list = list(roots or [])
    if not text:
        return roots_list

    def visit(node: ProcessNode) -> Optional[ProcessNode]:
        if _matches(node, text):
            return _clone_subtree(node)
        kept = [c for c in (visit(child) for child in node.children) if c is not None]
        if not kept:
            return None
        clone = ProcessNode(
            info=node.info,
            children=kept,
            depth=node.depth,
            total_cpu=node.total_cpu,
            total_rss_kb=node.total_rss_kb,
            total_mem_percent=node.total_mem_percent,
            descendants=node.descendants,
        )
        return clone

    return [kept for kept in (visit(root) for root in roots_list) if kept is not None]


def find_node(roots: Iterable[ProcessNode], pid: int) -> Optional[ProcessNode]:
    """Найти узел по PID (или ``None``)."""
    try:
        target = int(pid)
    except (TypeError, ValueError):
        return None
    for node, _depth in flatten_tree(roots):
        if node.pid == target:
            return node
    return None


def tree_stats(roots: Iterable[ProcessNode]) -> dict:
    """Сводка по лесу: количество процессов, суммарные CPU % и RSS (КБ)."""
    count = 0
    cpu = 0.0
    rss_kb = 0
    for node, _depth in flatten_tree(roots):
        count += 1
        cpu += max(0.0, float(node.info.cpu_percent or 0.0))
        rss_kb += max(0, int(node.info.rss_kb or 0))
    return {"count": count, "cpu_percent": round(cpu, 1), "rss_kb": rss_kb}


def fetch_process_tree(ssh, limit: int = 400) -> list[ProcessNode]:
    """Получить список процессов с Deck и вернуть построенное дерево."""
    processes = ProcessManager(ssh).list_processes(limit=limit)
    return build_process_tree(processes)
