"""Unit-тесты страницы «Процессы»: вид «Дерево» по умолчанию, переключение на список."""

from __future__ import annotations

import os
import tempfile
import types
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from steamdeck_manager.core import ProcessInfo, SettingsStore
from steamdeck_manager.core.process_tree import build_process_tree


def _proc(pid: int, ppid: int, name: str, cpu: float = 0.0, mem: float = 0.0, rss: int = 0) -> ProcessInfo:
    return ProcessInfo(
        pid=pid, ppid=ppid, user="deck", cpu_percent=cpu, mem_percent=mem, rss_kb=rss,
        etimes=10, state="S", name=name, args=f"/usr/bin/{name} --flag",
    )


SAMPLE = [
    _proc(1, 0, "init", 0.0, 0.1, 100),
    _proc(100, 1, "steam", 5.0, 2.0, 1000),
    _proc(101, 100, "reaper", 10.0, 1.0, 500),
    _proc(102, 101, "game.exe", 40.0, 10.0, 3000),
    _proc(200, 1, "sshd", 0.5, 0.2, 200),
]


class _FakeHost:
    def __init__(self) -> None:
        self.connected = True
        self.remote_calls: list[str] = []
        self.status_messages: list[tuple[str, str]] = []

    def run_remote(self, name, fn, on_ok=None, on_err=None, **kwargs):
        self.remote_calls.append(name)

    def set_status(self, text, kind="info"):
        self.status_messages.append((text, kind))

    def msg_info(self, *a, **k):
        pass

    def msg_error(self, *a, **k):
        pass

    def msg_warn(self, *a, **k):
        pass

    def confirm(self, *a, **k):
        return False

    def require_connection(self):
        return True


class ProcessesViewHelpersTests(unittest.TestCase):
    def test_normalize_and_load(self) -> None:
        from steamdeck_manager.gui.pages_processes import (
            MODE_LIST,
            MODE_TREE,
            VIEW_SETTING_KEY,
            load_processes_view,
            normalize_view_mode,
        )

        self.assertEqual(normalize_view_mode("list"), MODE_LIST)
        self.assertEqual(normalize_view_mode(" LIST "), MODE_LIST)
        self.assertEqual(normalize_view_mode("tree"), MODE_TREE)
        self.assertEqual(normalize_view_mode(None), MODE_TREE)
        self.assertEqual(normalize_view_mode("garbage"), MODE_TREE)
        self.assertEqual(load_processes_view(None), MODE_TREE)
        self.assertEqual(load_processes_view(types.SimpleNamespace(get=lambda k, d=None: "list")), MODE_LIST)
        self.assertEqual(load_processes_view(types.SimpleNamespace(get=lambda k, d=None: "tree")), MODE_TREE)

        class Broken:
            def get(self, key, default=None):
                raise RuntimeError("boom")

        self.assertEqual(load_processes_view(Broken()), MODE_TREE)

        class Mem:
            def __init__(self):
                self.data = {}

            def get(self, key, default=None):
                return self.data.get(key, default)

            def set(self, key, value):
                self.data[key] = value

        mem = Mem()
        self.assertEqual(load_processes_view(mem), MODE_TREE)
        mem.set(VIEW_SETTING_KEY, "list")
        self.assertEqual(load_processes_view(mem), MODE_LIST)


class ProcessesPageTreeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        try:
            from PySide6.QtWidgets import QApplication
        except Exception as exc:  # pragma: no cover
            raise unittest.SkipTest(f"PySide6 недоступен: {exc}")
        cls.app = QApplication.instance() or QApplication(["deckdeck-processes-test"])

    def _page(self, settings=None, host=None):
        from steamdeck_manager.gui.pages_processes import ProcessesPage

        host = host or _FakeHost()
        page = ProcessesPage(host, settings=settings)
        self.addCleanup(page.deleteLater)
        self.addCleanup(page.shutdown)
        return page, host

    def _temp_store(self) -> SettingsStore:
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        return SettingsStore(os.path.join(td.name, "settings.json"))

    def test_tree_is_default_view(self) -> None:
        page, _host = self._page(settings=self._temp_store())
        self.assertEqual(page.view_mode(), "tree")
        self.assertTrue(page.tree.rootIsDecorated())
        self.assertFalse(page.tree.isSortingEnabled())
        page.on_connected(None, None, "/home/deck")
        page._on_processes(SAMPLE)
        # корень — init; steam и sshd вложены; init → steam → reaper → game.exe
        self.assertEqual(page.tree.topLevelItemCount(), 1)
        init = page.tree.topLevelItem(0)
        self.assertEqual(init.info.pid, 1)
        self.assertEqual(init.childCount(), 2)
        steam = page._find_item(100)
        self.assertIsNotNone(steam)
        reaper = page._find_item(101)
        self.assertIsNotNone(reaper)
        game = page._find_item(102)
        self.assertIsNotNone(game)
        self.assertEqual(reaper.parent().info.pid, 100)
        self.assertEqual(game.parent().info.pid, 101)
        # по умолчанию ветки раскрыты
        self.assertTrue(init.isExpanded())
        self.assertTrue(steam.isExpanded())
        self.assertTrue(reaper.isExpanded())
        # подсказка поддерева у корня
        self.assertIn("Поддерево: 4 проц.", init.toolTip(0))
        self.assertIn("CPU 55.5%", init.toolTip(0))

    def test_toggle_to_list_and_persistence(self) -> None:
        store = self._temp_store()
        page, _host = self._page(settings=store)
        page.on_connected(None, None, "/home/deck")
        page._on_processes(SAMPLE)
        page.set_view_mode("list", persist=True)
        self.assertEqual(page.view_mode(), "list")
        self.assertEqual(store.get("processes_view"), "list")
        page._on_processes(SAMPLE)
        self.assertFalse(page.tree.rootIsDecorated())
        self.assertTrue(page.tree.isSortingEnabled())
        # плоский список: 5 процессов, первый — самый нагруженный по CPU
        self.assertEqual(page.tree.topLevelItemCount(), 5)
        self.assertEqual(page.tree.topLevelItem(0).info.pid, 102)
        # новая страница с тем же хранилищем открывается в сохранённом виде
        page2, _host2 = self._page(settings=store)
        self.assertEqual(page2.view_mode(), "list")
        self.assertFalse(page2.tree.rootIsDecorated())
        # обратно на дерево + сохранение
        page2.set_view_mode("tree", persist=True)
        self.assertEqual(store.get("processes_view"), "tree")
        self.assertTrue(page2.tree.rootIsDecorated())
        page2._on_processes(SAMPLE)
        self.assertEqual(page2.tree.topLevelItemCount(), 1)
        # новая страница без настройки — снова дерево
        page3, _host3 = self._page(settings=self._temp_store())
        self.assertEqual(page3.view_mode(), "tree")

    def test_tree_search_keeps_ancestors(self) -> None:
        page, _host = self._page(settings=self._temp_store())
        page.on_connected(None, None, "/home/deck")
        page._on_processes(SAMPLE)
        page.search.setText("game.exe")
        self.assertEqual(page.tree.topLevelItemCount(), 1)
        # в отфильтрованном дереве остаётся только ветка init → steam → reaper → game.exe
        init = page.tree.topLevelItem(0)
        self.assertEqual(init.childCount(), 1)
        self.assertEqual(init.child(0).info.pid, 100)
        self.assertEqual(init.child(0).child(0).info.pid, 101)
        self.assertEqual(init.child(0).child(0).child(0).info.pid, 102)
        self.assertIsNotNone(page._find_item(102))
        self.assertIsNotNone(page._find_item(100))  # предок найден
        self.assertEqual(len(page._all_items()), 4)  # init, steam, reaper, game.exe
        self.assertIn("Показано: 4 из 5", page.summary.text())
        page.search.setText("no-such-process-xyz")
        self.assertEqual(page.tree.topLevelItemCount(), 0)
        page.search.setText("")
        self.assertEqual(len(page._all_items()), 5)

    def test_collapse_state_and_selection_survive_refresh(self) -> None:
        page, _host = self._page(settings=self._temp_store())
        page.on_connected(None, None, "/home/deck")
        page._on_processes(SAMPLE)
        reaper = page._find_item(101)
        reaper.setExpanded(False)
        self.assertIn(101, page._collapsed_pids)
        page._on_processes(list(SAMPLE))  # как при автообновлении
        reaper2 = page._find_item(101)
        self.assertIsNotNone(reaper2)
        self.assertFalse(reaper2.isExpanded())
        self.assertTrue(page._find_item(1).isExpanded())
        # выделение сохраняется после обновления
        game = page._find_item(102)
        page.tree.setCurrentItem(game)
        game.setSelected(1)
        self.assertEqual(page._selected_pid(), 102)
        page._on_processes(list(SAMPLE))
        self.assertEqual(page._selected_pid(), 102)
        self.assertTrue(page.btn_term.isEnabled())

    def test_empty_process_list_tree_mode(self) -> None:
        page, _host = self._page(settings=self._temp_store())
        page.on_connected(None, None, "/home/deck")
        page._on_processes([])
        self.assertEqual(page.tree.topLevelItemCount(), 0)
        self.assertEqual(page._all_items(), [])
        self.assertIsNone(page._find_item(1))

    def test_columns_name_first_so_tree_indents_name(self) -> None:
        from steamdeck_manager.gui.pages_processes import COLUMN_NAMES, ProcessItem

        self.assertEqual(COLUMN_NAMES[0], "Имя")
        self.assertEqual(COLUMN_NAMES[1], "PID")
        page, _host = self._page(settings=self._temp_store())
        self.assertEqual(
            [page.tree.headerItem().text(i) for i in range(8)],
            COLUMN_NAMES,
        )
        item = ProcessItem(SAMPLE[1])
        self.assertEqual(item.text(0), "steam")
        self.assertEqual(item.text(1), "100")
        self.assertEqual(item.text(2), "deck")
        page.on_connected(None, None, "/home/deck")
        page._on_processes(SAMPLE)
        top = page.tree.topLevelItem(0)
        # В дереве отступы рисуются в колонке «Имя», а PID остаётся отдельной колонкой
        self.assertEqual(top.text(0), "init")
        self.assertEqual(top.text(1), "1")
        self.assertEqual(top.child(0).text(0), "steam")
        self.assertEqual(top.child(0).text(1), "100")

    def test_tree_hides_kernel_threads_and_ps_snapshot(self) -> None:
        from steamdeck_manager.gui.pages_processes import filter_tree_processes

        kernel = _proc(2, 0, "kthreadd")
        kworker = _proc(3, 2, "kworker/0:0")
        ps_snapshot = ProcessInfo(
            pid=777, ppid=1, user="deck", cpu_percent=99.0, mem_percent=0.1, rss_kb=100,
            etimes=1, state="R", name="ps",
            args="ps -eo pid,ppid,user,pcpu,pmem,rss,etimes,stat,comm,args --sort=-pcpu --no-headers",
        )
        filtered = filter_tree_processes(SAMPLE + [kernel, kworker, ps_snapshot])
        self.assertEqual(sorted(p.pid for p in filtered), [1, 100, 101, 102, 200])
        self.assertEqual(
            sorted(p.pid for p in filter_tree_processes([kernel, kworker], show_kernel=True)),
            [2, 3],
        )

        page, _host = self._page(settings=self._temp_store())
        page.on_connected(None, None, "/home/deck")
        page._on_processes(SAMPLE + [kernel, kworker, ps_snapshot])
        # В дереве только полезные процессы: без kthreadd/kworker и без самого ps
        self.assertEqual(page.tree.topLevelItemCount(), 1)
        self.assertEqual(page.tree.topLevelItem(0).text(0), "init")
        self.assertIsNone(page._find_item(2))
        self.assertIsNone(page._find_item(3))
        self.assertIsNone(page._find_item(777))
        self.assertIn("Процессов: 5", page.summary.text())
        self.assertFalse(page.kernel_chip.isHidden())
        self.assertIn("потока ядра", page.kernel_chip._text if hasattr(page.kernel_chip, "_text") else str(page.kernel_chip.text()))
        # В плоском списке состав прежний — видны все процессы
        page.set_view_mode("list", persist=False)
        page._on_processes(SAMPLE + [kernel, kworker, ps_snapshot])
        self.assertEqual(page.tree.topLevelItemCount(), 8)
        self.assertIsNotNone(page._find_item(2))
        self.assertIsNotNone(page._find_item(777))
        self.assertTrue(page.kernel_chip.isHidden())


if __name__ == "__main__":
    unittest.main()
