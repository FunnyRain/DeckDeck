"""Unit-тесты плагинов: core.plugins (манифесты, сканирование, состояние, действия) и PluginsDialog."""

from __future__ import annotations

import copy
import json
import os
import subprocess
import tempfile
import types
import unittest
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from steamdeck_manager.core import CommandResult, DeckSSHError
from steamdeck_manager.core import plugins as plugins_module
from steamdeck_manager.core.plugins import (
    ACTION_KINDS,
    DECK_COMMAND_TIMEOUT,
    EXAMPLE_PLUGIN_ID,
    MAX_MANIFEST_BYTES,
    PC_COMMAND_TIMEOUT,
    PluginAction,
    PluginError,
    PluginManifest,
    PluginStateStore,
    create_plugin_template,
    default_plugins_dir,
    default_plugins_state_path,
    ensure_example_plugin,
    load_plugin_manifest,
    parse_plugin_manifest,
    run_pc_command,
    run_plugin_action,
    scan_plugins,
    scan_plugins_with_errors,
)
from steamdeck_manager.tests.fakes import RecordingSSH


def _action(action_id: str = "run", kind: str = "deck_command", **overrides) -> dict:
    data = {"id": action_id, "title": "Действие", "kind": kind}
    if kind == "url":
        data["url"] = "https://example.com/"
    else:
        data["command"] = "echo hi"
    data.update(overrides)
    return data


def _manifest(plugin_id: str = "my-plugin", **overrides) -> dict:
    data = {
        "id": plugin_id,
        "name": "Мой плагин",
        "version": "1.0.0",
        "description": "Описание плагина",
        "author": "Автор",
        "triggers": ["on_connect"],
        "actions": [
            _action("deck-run", "deck_command", title="Команда на Deck", command="echo hi", confirm=True),
            _action("pc-run", "pc_command", title="Команда на ПК", command="echo deckdeck-ok"),
            _action("open-site", "url", title="Сайт", url="https://example.com/", confirm=True),
        ],
    }
    data.update(overrides)
    return data


def _write_plugin(base: str, folder: str, data=None, raw_text: str | None = None) -> str:
    folder_path = os.path.join(base, folder)
    os.makedirs(folder_path, exist_ok=True)
    path = os.path.join(folder_path, "plugin.json")
    with open(path, "w", encoding="utf-8") as fh:
        if raw_text is not None:
            fh.write(raw_text)
        else:
            json.dump(data, fh, ensure_ascii=False, indent=2)
    return folder_path


class ManifestTests(unittest.TestCase):
    def test_parse_valid_manifest_and_defaults(self) -> None:
        data = _manifest(
            id="my-plugin",
            name="  Мой плагин  ",
            actions=[
                _action("deck-run", "deck_command", title="На Deck", command="  echo hi  "),
                _action("pc-run", "pc_command", title="На ПК", command="echo deckdeck-ok", needs_connection=True, description=" Локально "),
                _action("open-site", "url", title="Сайт", url=" https://example.com/a?b=1 ", confirm=True),
                _action("explicit", "deck_command", title="Без проверки", needs_connection=False),
            ],
        )
        manifest = parse_plugin_manifest(data, path="C:/plugins/x")
        self.assertIsInstance(manifest, PluginManifest)
        self.assertEqual(manifest.id, "my-plugin")
        self.assertEqual(manifest.name, "Мой плагин")
        self.assertEqual(manifest.version, "1.0.0")
        self.assertEqual(manifest.description, "Описание плагина")
        self.assertEqual(manifest.author, "Автор")
        self.assertEqual(manifest.triggers, ["on_connect"])
        self.assertTrue(manifest.path.endswith("x") or manifest.path.endswith("x\\") or manifest.path.endswith("x/"))
        self.assertEqual([a.id for a in manifest.actions], ["deck-run", "pc-run", "open-site", "explicit"])
        self.assertEqual(set(ACTION_KINDS), {"deck_command", "pc_command", "url"})

        deck, pc, url, explicit = manifest.actions
        for action in manifest.actions:
            self.assertIsInstance(action, PluginAction)
            self.assertEqual(action.plugin_id, "my-plugin")
        self.assertEqual(deck.command, "echo hi")
        self.assertEqual(deck.url, "")
        self.assertTrue(deck.requires_connection)  # по умолчанию для deck_command
        self.assertTrue(deck.needs_connection)
        self.assertFalse(deck.confirm)
        self.assertEqual(deck.description, "")

        self.assertEqual(pc.command, "echo deckdeck-ok")
        self.assertTrue(pc.needs_connection)  # явно указано
        self.assertTrue(pc.requires_connection)
        self.assertEqual(pc.description, "Локально")
        self.assertFalse(pc.confirm)

        self.assertEqual(url.url, "https://example.com/a?b=1")
        self.assertEqual(url.command, "")
        self.assertFalse(url.requires_connection)  # по умолчанию для url
        self.assertFalse(url.needs_connection)
        self.assertTrue(url.confirm)
        self.assertEqual(url.display_target(), url.url)
        self.assertEqual(deck.display_target(), "echo hi")

        self.assertFalse(explicit.needs_connection)
        self.assertFalse(explicit.requires_connection)

        # ручная конструкция с needs_connection=None
        manual_deck = PluginAction("a1", "A", "deck_command", command="x")
        manual_pc = PluginAction("a2", "B", "pc_command", command="x")
        self.assertTrue(manual_deck.requires_connection)
        self.assertFalse(manual_pc.requires_connection)

        # to_dict / get_action
        self.assertEqual(manifest.get_action("pc-run").title, "На ПК")
        self.assertIsNone(manifest.get_action("nope"))
        as_dict = manifest.to_dict()
        self.assertEqual(as_dict["id"], "my-plugin")
        self.assertEqual(len(as_dict["actions"]), 4)
        self.assertEqual(as_dict["triggers"], ["on_connect"])
        parsed_again = parse_plugin_manifest(as_dict)
        self.assertEqual([a.to_dict() for a in parsed_again.actions], [a.to_dict() for a in manifest.actions])

        # triggers необязательны, author/description необязательны
        minimal = {"id": "ab", "name": "Min", "version": "0.1", "actions": [_action("a", "pc_command")]}
        m2 = parse_plugin_manifest(minimal)
        self.assertEqual(m2.triggers, [])
        self.assertEqual(m2.description, "")
        self.assertEqual(m2.author, "")
        # "minimal" не проходит по id (больше 2 символов? нет — "minimal" валиден), проверим границы id
        for valid_id in ("ab", "a1", "a" * 64, "my.plugin_name-1"):
            data = _manifest(id=valid_id)
            self.assertEqual(parse_plugin_manifest(data).id, valid_id)

    def test_invalid_manifests(self) -> None:
        def mut(**changes):
            data = _manifest()
            data.update(changes)
            return data

        def actions(*items):
            return mut(actions=list(items))

        base_action = _action()
        cases: list[object] = [
            [],
            "string",
            None,
            mut(id="a"),
            mut(id="A-plugin"),
            mut(id="-plugin"),
            mut(id="my plugin"),
            mut(id="../evil"),
            mut(id="ab/cd"),
            mut(id="a" * 65),
            mut(id=123),
            mut(id=None),
            mut(name=""),
            mut(name="   "),
            mut(name=5),
            mut(name="x" * 81),
            mut(version=""),
            mut(version=1),
            mut(description=[]),
            mut(description="x" * 501),
            mut(author=5),
            mut(triggers="on_connect"),
            mut(triggers=["on_connect", "nope"]),
            mut(triggers=[1]),
            mut(actions=None),
            mut(actions={}),
            mut(actions=[]),
            mut(actions=["not a dict"]),
            mut(actions=[_action(), _action()]),  # дублирующийся id
            actions(_action(id="Bad")),
            actions(_action(id="a b")),
            actions(_action(id="")),
            actions(_action(title="")),
            actions(_action(title=5)),
            actions(_action(kind="magic")),
            actions(_action(kind=5)),
            actions({"id": "x", "title": "X", "kind": "deck_command"}),
            actions({"id": "x", "title": "X", "kind": "deck_command", "command": "   "}),
            actions({"id": "x", "title": "X", "kind": "deck_command", "command": 42}),
            actions({"id": "x", "title": "X", "kind": "pc_command", "command": "echo\x00hi"}),
            actions({"id": "x", "title": "X", "kind": "deck_command", "command": "x" * 4001}),
            actions({"id": "x", "title": "X", "kind": "url"}),
            actions({"id": "x", "title": "X", "kind": "url", "url": ""}),
            actions({"id": "x", "title": "X", "kind": "url", "url": "ftp://example.com/"}),
            actions({"id": "x", "title": "X", "kind": "url", "url": "file:///etc/passwd"}),
            actions({"id": "x", "title": "X", "kind": "url", "url": "javascript:alert(1)"}),
            actions({"id": "x", "title": "X", "kind": "url", "url": "https://example.com/a b"}),
            actions({"id": "x", "title": "X", "kind": "url", "url": "not a url"}),
            actions({"id": "x", "title": "X", "kind": "url", "url": 42}),
            actions(_action(confirm="yes")),
            actions(_action(confirm=1)),
            actions(_action(needs_connection="yes")),
            actions(_action(needs_connection=1)),
            actions(_action(description=5)),
            actions(_action(command=5)),
            mut(actions=[_action("ok"), _action("ok", "url")]),
        ]
        for index, case in enumerate(cases):
            with self.subTest(index=index, case=case):
                with self.assertRaises(PluginError):
                    parse_plugin_manifest(case)
        # проверяем, что базовый манифест валиден (копии не испортили шаблон)
        self.assertEqual(parse_plugin_manifest(_manifest()).id, "my-plugin")

    def test_load_and_scan_plugins(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            _write_plugin(td, "good-one", _manifest("good-one"))
            _write_plugin(td, "good-two", _manifest("zeta"))
            _write_plugin(td, "broken-json", raw_text="{not json")
            os.makedirs(os.path.join(td, "no-manifest"))
            _write_plugin(td, "bad-id", _manifest("Bad ID"))
            _write_plugin(td, "dup", _manifest("good-one"))
            _write_plugin(td, ".hidden", _manifest("hidden-one"))
            with open(os.path.join(td, "README.md"), "w", encoding="utf-8") as fh:
                fh.write("readme")
            # слишком большой манифест
            huge_folder = os.path.join(td, "huge")
            os.makedirs(huge_folder)
            with open(os.path.join(huge_folder, "plugin.json"), "w", encoding="utf-8") as fh:
                fh.write("{" + " " * (MAX_MANIFEST_BYTES + 5) + "}")

            plugins = scan_plugins(td)
            self.assertEqual([p.id for p in plugins], ["good-one", "zeta"])
            for plugin in plugins:
                self.assertTrue(os.path.isdir(plugin.path))
                self.assertEqual(len(plugin.actions), 3)
            self.assertEqual(plugins[0].get_action("deck-run").command, "echo hi")

            plugins2, errors = scan_plugins_with_errors(td)
            self.assertEqual([p.id for p in plugins2], ["good-one", "zeta"])
            self.assertEqual(len(errors), 5)
            joined = "\n".join(errors)
            self.assertIn("broken-json", joined)
            self.assertIn("no-manifest", joined)
            self.assertIn("bad-id", joined)
            self.assertIn("dup", joined)
            self.assertIn("уже используется", joined)
            self.assertIn("huge", joined)

            # отсутствующая и пустая папки
            self.assertEqual(scan_plugins(os.path.join(td, "missing")), [])
            self.assertEqual(scan_plugins_with_errors(os.path.join(td, "missing")), ([], []))
            empty = os.path.join(td, "empty")
            os.makedirs(empty)
            self.assertEqual(scan_plugins_with_errors(empty), ([], []))

    def test_load_plugin_manifest_errors(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            with self.assertRaises(PluginError):
                load_plugin_manifest(os.path.join(td, "missing"))
            with self.assertRaises(PluginError):
                load_plugin_manifest(td)
            folder = _write_plugin(td, "bad", raw_text="{oops")
            with self.assertRaises(PluginError) as ctx:
                load_plugin_manifest(folder)
            self.assertIn("JSON", str(ctx.exception))
            folder2 = _write_plugin(td, "bad2", _manifest("Bad ID"))
            with self.assertRaises(PluginError) as ctx2:
                load_plugin_manifest(folder2)
            self.assertIn("id", str(ctx2.exception))
            folder3 = _write_plugin(td, "good", _manifest("good-one"))
            manifest = load_plugin_manifest(folder3)
            self.assertEqual(manifest.id, "good-one")
            self.assertEqual(manifest.path, os.path.abspath(folder3))

    def test_default_paths(self) -> None:
        with mock.patch.dict(os.environ, {"APPDATA": r"C:\FakeAppData"}):
            self.assertEqual(
                default_plugins_dir(),
                os.path.join(r"C:\FakeAppData", "SteamDeckManager", "plugins"),
            )
            self.assertEqual(
                default_plugins_state_path(),
                os.path.join(r"C:\FakeAppData", "SteamDeckManager", "plugins_state.json"),
            )


class ExamplePluginAndStateTests(unittest.TestCase):
    def test_ensure_example_plugin(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            plugins_dir = os.path.join(td, "plugins")
            folder = ensure_example_plugin(plugins_dir)
            self.assertEqual(folder, os.path.join(os.path.abspath(plugins_dir), EXAMPLE_PLUGIN_ID))
            self.assertTrue(os.path.isfile(os.path.join(folder, "plugin.json")))
            self.assertTrue(os.path.isfile(os.path.join(folder, "README.md")))
            with open(os.path.join(folder, "README.md"), encoding="utf-8") as fh:
                self.assertIn("plugin.json", fh.read())

            plugins = scan_plugins(plugins_dir)
            self.assertEqual([p.id for p in plugins], [EXAMPLE_PLUGIN_ID])
            example = plugins[0]
            self.assertEqual({a.kind for a in example.actions}, {"deck_command", "pc_command", "url"})
            self.assertEqual(example.version, "1.0.0")
            self.assertEqual(example.author, "DeckDeck")
            # triggers зарезервировано и в примере не используется
            self.assertEqual(example.triggers, [])
            by_kind = {a.kind: a for a in example.actions}
            self.assertTrue(by_kind["deck_command"].requires_connection)
            self.assertFalse(by_kind["pc_command"].requires_connection)
            self.assertTrue(by_kind["url"].url.startswith("https://"))
            self.assertTrue(by_kind["url"].confirm)

            # пример не включён автоматически (состояние по умолчанию — выключен)
            state = PluginStateStore(os.path.join(td, "plugins_state.json"))
            self.assertFalse(state.is_enabled(EXAMPLE_PLUGIN_ID))
            self.assertFalse(os.path.exists(state.path))

            # идемпотентность: существующие файлы не перезаписываются
            readme = os.path.join(folder, "README.md")
            with open(readme, "a", encoding="utf-8") as fh:
                fh.write("\nmarker-123\n")
            manifest_path = os.path.join(folder, "plugin.json")
            with open(manifest_path, "r", encoding="utf-8") as fh:
                original = fh.read()
            folder_again = ensure_example_plugin(plugins_dir)
            self.assertEqual(folder_again, folder)
            with open(readme, "r", encoding="utf-8") as fh:
                self.assertIn("marker-123", fh.read())
            with open(manifest_path, "r", encoding="utf-8") as fh:
                self.assertEqual(fh.read(), original)

    def test_create_plugin_template(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            plugins_dir = os.path.join(td, "plugins")
            folder = create_plugin_template(plugins_dir, "my-plugin")
            self.assertEqual(folder, os.path.join(os.path.abspath(plugins_dir), "my-plugin"))
            manifest = load_plugin_manifest(folder)
            self.assertEqual(manifest.id, "my-plugin")
            self.assertEqual(manifest.name, "my-plugin")
            self.assertEqual(manifest.version, "1.0.0")
            self.assertEqual({a.kind for a in manifest.actions}, {"deck_command", "pc_command", "url"})
            readme_path = os.path.join(folder, "README.md")
            self.assertTrue(os.path.isfile(readme_path))
            with open(readme_path, encoding="utf-8") as fh:
                readme = fh.read()
            self.assertIn("my-plugin", readme)
            self.assertIn("plugin.json", readme)
            # шаблон не включается автоматически
            state = PluginStateStore(os.path.join(td, "plugins_state.json"))
            self.assertFalse(state.is_enabled("my-plugin"))
            self.assertFalse(os.path.exists(state.path))
            # id приводится к нижнему регистру, имя можно задать
            folder2 = create_plugin_template(plugins_dir, " My-Second ", name="Второй плагин")
            manifest2 = load_plugin_manifest(folder2)
            self.assertEqual(manifest2.id, "my-second")
            self.assertEqual(manifest2.name, "Второй плагин")
            # существующая папка/некорректный id/длинное имя
            for bad in ("My-Second", "a", "bad id", "../evil", "UPPER!", ""):
                with self.subTest(bad=bad):
                    with self.assertRaises(PluginError):
                        create_plugin_template(plugins_dir, bad)
            with self.assertRaises(PluginError):
                create_plugin_template(plugins_dir, "ok-id", name="x" * 81)
            taken = os.path.join(plugins_dir, "taken")
            with open(taken, "w", encoding="utf-8") as fh:
                fh.write("file")
            with self.assertRaises(PluginError):
                create_plugin_template(plugins_dir, "taken")
            # пустая существующая папка допустима
            os.makedirs(os.path.join(plugins_dir, "empty-one"))
            created = create_plugin_template(plugins_dir, "empty-one")
            self.assertTrue(os.path.isfile(os.path.join(created, "plugin.json")))

    def test_repository_examples_and_docs(self) -> None:
        root = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
        examples_dir = os.path.join(root, "examples", "plugins")
        self.assertTrue(os.path.isdir(examples_dir))
        plugins, errors = scan_plugins_with_errors(examples_dir)
        self.assertEqual(errors, [])
        self.assertEqual(
            sorted(p.id for p in plugins),
            ["deck-report", "example-hello", "my-plugin", "pc-tools"],
        )
        by_id = {p.id: p for p in plugins}
        self.assertEqual({a.kind for a in by_id["deck-report"].actions}, {"deck_command", "url"})
        self.assertEqual({a.kind for a in by_id["pc-tools"].actions}, {"pc_command"})
        self.assertEqual({a.kind for a in by_id["example-hello"].actions}, {"deck_command", "pc_command", "url"})
        for plugin in plugins:
            self.assertTrue(plugin.actions)
            for action in plugin.actions:
                self.assertIn(action.kind, ACTION_KINDS)
                self.assertTrue(action.title.strip())
        for rel in ("docs/ru/plugins.md", "docs/en/plugins.md"):
            path = os.path.join(root, *rel.split("/"))
            self.assertTrue(os.path.isfile(path), rel)
            with open(path, encoding="utf-8") as fh:
                text = fh.read()
            for token in ("plugin.json", "deck_command", "pc_command", "url", "create_plugin_template"):
                self.assertIn(token, text)

    def test_state_store(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, "nested", "plugins_state.json")
            store = PluginStateStore(path)
            self.assertFalse(store.is_enabled("my-plugin"))
            self.assertEqual(store.enabled_map(), {})
            store.set_enabled("my-plugin", True)
            store.set_enabled("example-hello", False)
            self.assertTrue(store.is_enabled("my-plugin"))
            self.assertFalse(store.is_enabled("example-hello"))
            self.assertEqual(store.enabled_map(), {"example-hello": False, "my-plugin": True})
            with open(path, "r", encoding="utf-8") as fh:
                raw = json.load(fh)
            self.assertEqual(raw["version"], PluginStateStore.FORMAT_VERSION)
            self.assertEqual(raw["enabled"], {"example-hello": False, "my-plugin": True})
            self.assertEqual([f for f in os.listdir(os.path.dirname(path)) if f.endswith(".tmp")], [])
            # перечитывается новым экземпляром
            store2 = PluginStateStore(path)
            self.assertTrue(store2.is_enabled("my-plugin"))
            store2.set_enabled("my-plugin", False)
            self.assertFalse(store2.is_enabled("my-plugin"))
            self.assertFalse(store.is_enabled("my-plugin"))
            # короткий валидный id
            store.set_enabled("ab", True)
            self.assertTrue(store.is_enabled("ab"))
            # невалидные id
            for bad in ("", "A", "../evil", "my plugin", None):
                with self.subTest(bad=bad):
                    with self.assertRaises(PluginError):
                        store.set_enabled(bad, True)

            # битый файл → всё выключено
            with open(path, "w", encoding="utf-8") as fh:
                fh.write("{broken")
            self.assertEqual(store.enabled_map(), {})
            self.assertFalse(store.is_enabled("my-plugin"))
            # старый формат "plugins" и мусорные значения
            with open(path, "w", encoding="utf-8") as fh:
                json.dump({"plugins": {"my-plugin": True, "bad id": True, "other": "yes"}}, fh)
            self.assertEqual(store.enabled_map(), {"my-plugin": True})
            # запись после битого файла снова работает
            store.set_enabled("my-plugin", False)
            self.assertEqual(PluginStateStore(path).enabled_map(), {"my-plugin": False})


class RunPluginActionTests(unittest.TestCase):
    def test_deck_command(self) -> None:
        action = PluginAction("run", "Запуск", "deck_command", command="  echo hi  ")
        ssh = RecordingSSH([CommandResult("echo hi", "hi\n", "", 0)])
        result = run_plugin_action(ssh, action)
        self.assertIsInstance(result, CommandResult)
        self.assertEqual(result.exit_code, 0)
        self.assertEqual(result.stdout, "hi\n")
        self.assertEqual(ssh.calls, ["echo hi"])
        self.assertEqual(ssh.commands[0][1], DECK_COMMAND_TIMEOUT)

        ssh_t = RecordingSSH()
        run_plugin_action(ssh_t, action, timeout=4.5)
        self.assertEqual(ssh_t.commands[0][1], 4.5)

        # ненулевой код возврата не превращается в исключение
        ssh_fail = RecordingSSH([CommandResult("echo hi", "", "boom", 2)])
        result = run_plugin_action(ssh_fail, action)
        self.assertEqual(result.exit_code, 2)
        self.assertEqual(result.stderr, "boom")

        # нет подключения
        with self.assertRaises(PluginError):
            run_plugin_action(None, action)
        # ошибка ssh пробрасывается
        with self.assertRaises(DeckSSHError):
            run_plugin_action(RecordingSSH([DeckSSHError("timeout")]), action)
        # пустая команда
        empty = PluginAction("run", "Запуск", "deck_command", command="   ")
        with self.assertRaises(PluginError):
            run_plugin_action(RecordingSSH(), empty)
        # некорректный таймаут
        with self.assertRaises(PluginError):
            run_plugin_action(RecordingSSH(), action, timeout=0)

    def test_pc_command(self) -> None:
        action = PluginAction("pc", "ПК", "pc_command", command="echo deckdeck-plugin-ok")
        output = run_plugin_action(None, action)
        self.assertIsInstance(output, str)
        self.assertIn("deckdeck-plugin-ok", output)

        self.assertIn("deckdeck-plugin-ok", run_pc_command("echo deckdeck-plugin-ok"))

        # параметры запуска и таймаут
        with mock.patch.object(plugins_module.subprocess, "run") as run:
            run.return_value = types.SimpleNamespace(returncode=0, stdout=" ok \n", stderr="")
            out = run_plugin_action(None, PluginAction("pc", "ПК", "pc_command", command="echo ok"), timeout=2.5)
            self.assertEqual(out, "ok")
            run.assert_called_once()
            args, kwargs = run.call_args
            self.assertEqual(args[0], "echo ok")
            self.assertTrue(kwargs["shell"])
            self.assertTrue(kwargs["capture_output"])
            self.assertTrue(kwargs["text"])
            self.assertEqual(kwargs["timeout"], 2.5)

        # ненулевой код возврата → PluginError с деталями
        with mock.patch.object(plugins_module.subprocess, "run") as run:
            run.return_value = types.SimpleNamespace(returncode=3, stdout="", stderr="bad things\n")
            with self.assertRaises(PluginError) as ctx:
                run_plugin_action(None, PluginAction("pc", "ПК", "pc_command", command="bad"))
            self.assertIn("bad things", str(ctx.exception))

        # таймаут → PluginError
        with mock.patch.object(plugins_module.subprocess, "run") as run:
            run.side_effect = subprocess.TimeoutExpired(cmd="sleep", timeout=PC_COMMAND_TIMEOUT)
            with self.assertRaises(PluginError) as ctx:
                run_plugin_action(None, PluginAction("pc", "ПК", "pc_command", command="sleep 100"))
            self.assertIn("таймаут", str(ctx.exception))

        # пустая команда
        with self.assertRaises(PluginError):
            run_plugin_action(None, PluginAction("pc", "ПК", "pc_command", command="  "))

    def test_url_action(self) -> None:
        action = PluginAction("open", "Открыть", "url", url="https://example.com/page?x=1")
        calls: list[str] = []

        def opener(url: str) -> bool:
            calls.append(url)
            return True

        self.assertIs(run_plugin_action(None, action, opener=opener), True)
        self.assertEqual(calls, ["https://example.com/page?x=1"])
        self.assertIs(run_plugin_action(None, action, opener=lambda url: False), False)

        # по умолчанию используется webbrowser.open
        with mock.patch.object(plugins_module.webbrowser, "open", return_value=True) as wb_open:
            self.assertIs(run_plugin_action(None, action), True)
            wb_open.assert_called_once_with("https://example.com/page?x=1")

        # недопустимые схемы отклоняются до вызова opener
        for bad in ("javascript:alert(1)", "file:///etc/passwd", "ftp://example.com/", "http://", ""):
            with self.subTest(url=bad):
                calls.clear()
                bad_action = PluginAction("open", "Открыть", "url", url=bad)
                with self.assertRaises(PluginError):
                    run_plugin_action(None, bad_action, opener=opener)
                self.assertEqual(calls, [])

        # ошибка opener превращается в PluginError
        def broken(url: str) -> bool:
            raise RuntimeError("no browser")

        with self.assertRaises(PluginError) as ctx:
            run_plugin_action(None, action, opener=broken)
        self.assertIn("no browser", str(ctx.exception))

    def test_invalid_action_objects(self) -> None:
        with self.assertRaises(PluginError):
            run_plugin_action(None, "not an action")  # type: ignore[arg-type]
        with self.assertRaises(PluginError):
            run_plugin_action(None, PluginAction("x", "X", "magic", command="x"))


class PluginsDialogTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        try:
            from PySide6.QtWidgets import QApplication
        except Exception as exc:  # pragma: no cover
            raise unittest.SkipTest(f"PySide6 недоступен: {exc}")
        cls.app = QApplication.instance() or QApplication(["deckdeck-plugins-test"])

    def _host(self, connected: bool = True):
        calls: list[dict] = []

        def run_remote(name, fn, on_ok=None, on_err=None, auto_reconnect=True, use_lock=True):
            calls.append(
                {
                    "name": name,
                    "fn": fn,
                    "on_ok": on_ok,
                    "on_err": on_err,
                    "auto_reconnect": auto_reconnect,
                }
            )

        def spawn(fn, name="worker"):
            fn()
            return None

        def ui_post(fn):
            fn()

        return types.SimpleNamespace(
            connected=connected,
            status={},
            run_remote=run_remote,
            confirm=mock.Mock(return_value=True),
            set_status=mock.Mock(),
            notify=mock.Mock(),
            msg_info=mock.Mock(),
            msg_error=mock.Mock(),
            require_connection=mock.Mock(return_value=True),
            spawn=spawn,
            ui_post=ui_post,
            _calls=calls,
        )

    def _dialog(self, host, plugins_dir: str, state_path: str):
        from steamdeck_manager.gui.plugins_dialog import PluginsDialog

        dlg = PluginsDialog(None, host, plugins_dir=plugins_dir, state_store=PluginStateStore(state_path))
        self.addCleanup(dlg.deleteLater)
        self.addCleanup(dlg.close)
        return dlg

    def _tempdir(self) -> str:
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        return td.name

    def test_first_run_creates_example_and_lists_disabled(self) -> None:
        td = self._tempdir()
        plugins_dir = os.path.join(td, "plugins")
        state_path = os.path.join(td, "plugins_state.json")
        host = self._host()
        dlg = self._dialog(host, plugins_dir, state_path)
        self.assertTrue(os.path.isdir(plugins_dir))
        self.assertTrue(os.path.isfile(os.path.join(plugins_dir, EXAMPLE_PLUGIN_ID, "plugin.json")))
        self.assertEqual(list(dlg._rows), [EXAMPLE_PLUGIN_ID])
        row = dlg._rows[EXAMPLE_PLUGIN_ID]
        self.assertFalse(row["check"].isChecked())
        self.assertEqual(row["chip"]._text, "Выключен")
        self.assertEqual(len(row["buttons"]), 3)
        for btn in row["buttons"].values():
            self.assertFalse(btn.isEnabled())
        self.assertEqual(host._calls, [])
        self.assertIn("Плагинов: 1", dlg.status_label.text())
        self.assertTrue(dlg.errors_label.isHidden())
        # пример не включён в файле состояния
        self.assertFalse(PluginStateStore(state_path).is_enabled(EXAMPLE_PLUGIN_ID))

    def test_toggle_enables_and_persists(self) -> None:
        td = self._tempdir()
        plugins_dir = os.path.join(td, "plugins")
        state_path = os.path.join(td, "plugins_state.json")
        _write_plugin(plugins_dir, "my-plugin", _manifest("my-plugin"))
        host = self._host()
        dlg = self._dialog(host, plugins_dir, state_path)
        row = dlg._rows["my-plugin"]
        self.assertFalse(row["check"].isChecked())
        self.assertEqual(row["chip"]._text, "Выключен")
        self.assertFalse(row["buttons"]["deck-run"].isEnabled())

        row["check"].setChecked(True)
        self.assertTrue(row["enabled"])
        self.assertEqual(row["chip"]._text, "Включён")
        self.assertTrue(PluginStateStore(state_path).is_enabled("my-plugin"))
        for btn in row["buttons"].values():
            self.assertTrue(btn.isEnabled())
        self.assertIn("включён", dlg.status_label.text())

        row["check"].setChecked(False)
        self.assertFalse(row["enabled"])
        self.assertEqual(row["chip"]._text, "Выключен")
        self.assertFalse(PluginStateStore(state_path).is_enabled("my-plugin"))
        for btn in row["buttons"].values():
            self.assertFalse(btn.isEnabled())

        # состояние подхватывается при повторном открытии
        row["check"].setChecked(True)
        dlg.close()
        host2 = self._host()
        dlg2 = self._dialog(host2, plugins_dir, state_path)
        self.assertTrue(dlg2._rows["my-plugin"]["check"].isChecked())
        self.assertTrue(dlg2._rows["my-plugin"]["buttons"]["deck-run"].isEnabled())

    def test_deck_action_confirm_run_and_errors(self) -> None:
        td = self._tempdir()
        plugins_dir = os.path.join(td, "plugins")
        state_path = os.path.join(td, "plugins_state.json")
        _write_plugin(plugins_dir, "my-plugin", _manifest("my-plugin"))
        state = PluginStateStore(state_path)
        state.set_enabled("my-plugin", True)
        host = self._host()
        dlg = self._dialog(host, plugins_dir, state_path)
        row = dlg._rows["my-plugin"]
        btn = row["buttons"]["deck-run"]

        # подтверждение отменено — ничего не выполняется
        host.confirm.return_value = False
        btn.click()
        host.confirm.assert_called_once()
        self.assertEqual(host._calls, [])
        self.assertIsNone(dlg._busy)

        # подтверждено — действие уходит в host.run_remote("plugin-action")
        host.confirm.return_value = True
        btn.click()
        self.assertEqual(len(host._calls), 1)
        call = host._calls[0]
        self.assertEqual(call["name"], "plugin-action")
        self.assertTrue(call["auto_reconnect"])
        self.assertEqual(dlg._busy, "my-plugin:deck-run")
        for b in row["buttons"].values():
            self.assertFalse(b.isEnabled())

        ssh = RecordingSSH([CommandResult("echo hi", "hi from deck\n", "", 0)])
        result = call["fn"](ssh, None)
        self.assertEqual(ssh.calls, ["echo hi"])
        self.assertEqual(ssh.commands[0][1], DECK_COMMAND_TIMEOUT)
        call["on_ok"](result)
        self.assertIsNone(dlg._busy)
        self.assertIn("выполнено", dlg.status_label.text())
        self.assertFalse(dlg.result_view.isHidden())
        self.assertIn("hi from deck", dlg.result_view.toPlainText())
        for b in row["buttons"].values():
            self.assertTrue(b.isEnabled())

        # ненулевой код возврата
        btn.click()
        call2 = host._calls[-1]
        result2 = call2["fn"](RecordingSSH([CommandResult("echo hi", "", "command failed", 3)]), None)
        call2["on_ok"](result2)
        self.assertIsNone(dlg._busy)
        self.assertIn("ошибка", dlg.status_label.text().lower())
        self.assertIn("код 3", dlg.status_label.text())
        self.assertIn("command failed", dlg.result_view.toPlainText())

        # ошибка SSH через on_err
        btn.click()
        call3 = host._calls[-1]
        call3["on_err"]("ssh down")
        self.assertIsNone(dlg._busy)
        self.assertIn("ssh down", dlg.status_label.text())
        self.assertIn("ssh down", dlg.result_view.toPlainText())
        self.assertTrue(row["buttons"]["deck-run"].isEnabled())

    def test_deck_action_disconnected(self) -> None:
        td = self._tempdir()
        plugins_dir = os.path.join(td, "plugins")
        state_path = os.path.join(td, "plugins_state.json")
        _write_plugin(plugins_dir, "my-plugin", _manifest("my-plugin"))
        PluginStateStore(state_path).set_enabled("my-plugin", True)
        host = self._host(connected=False)
        dlg = self._dialog(host, plugins_dir, state_path)
        row = dlg._rows["my-plugin"]
        row["buttons"]["deck-run"].click()
        self.assertEqual(host._calls, [])
        self.assertIn("Нет подключения", dlg.status_label.text())
        host.require_connection.assert_called_once()
        self.assertIsNone(dlg._busy)

    def test_pc_action_success_and_error(self) -> None:
        td = self._tempdir()
        plugins_dir = os.path.join(td, "plugins")
        state_path = os.path.join(td, "plugins_state.json")
        _write_plugin(plugins_dir, "my-plugin", _manifest("my-plugin"))
        PluginStateStore(state_path).set_enabled("my-plugin", True)
        host = self._host(connected=False)  # команде на ПК подключение не нужно
        dlg = self._dialog(host, plugins_dir, state_path)
        row = dlg._rows["my-plugin"]
        row["buttons"]["pc-run"].click()
        self.assertEqual(host._calls, [])
        self.assertIsNone(dlg._busy)
        self.assertIn("deckdeck-ok", dlg.result_view.toPlainText())
        self.assertIn("выполнено", dlg.status_label.text())
        self.assertTrue(row["buttons"]["pc-run"].isEnabled())

        # ошибка команды (через подмену run_plugin_action в модуле диалога)
        from steamdeck_manager.gui import plugins_dialog as pd

        with mock.patch.object(pd, "run_plugin_action", side_effect=PluginError("pc сломалась")):
            row["buttons"]["pc-run"].click()
        self.assertIsNone(dlg._busy)
        self.assertIn("pc сломалась", dlg.status_label.text())
        self.assertIn("pc сломалась", dlg.result_view.toPlainText())
        self.assertTrue(row["buttons"]["pc-run"].isEnabled())

    def test_url_action_uses_desktop_services(self) -> None:
        from PySide6.QtCore import QUrl
        from steamdeck_manager.gui import plugins_dialog as pd

        td = self._tempdir()
        plugins_dir = os.path.join(td, "plugins")
        state_path = os.path.join(td, "plugins_state.json")
        _write_plugin(plugins_dir, "my-plugin", _manifest("my-plugin"))
        PluginStateStore(state_path).set_enabled("my-plugin", True)
        host = self._host(connected=False)
        dlg = self._dialog(host, plugins_dir, state_path)
        row = dlg._rows["my-plugin"]
        btn = row["buttons"]["open-site"]

        with mock.patch.object(pd.QDesktopServices, "openUrl", return_value=True) as open_url:
            btn.click()
            host.confirm.assert_called_once()
            open_url.assert_called_once()
            arg = open_url.call_args[0][0]
            self.assertIsInstance(arg, QUrl)
            self.assertEqual(arg.toString(), "https://example.com/")
            self.assertEqual(host._calls, [])
            self.assertIn("ссылка открыта", dlg.status_label.text())
            self.assertIn("https://example.com/", dlg.result_view.toPlainText())
            self.assertIsNone(dlg._busy)
            self.assertTrue(btn.isEnabled())

        with mock.patch.object(pd.QDesktopServices, "openUrl", return_value=False) as open_url:
            btn.click()
            open_url.assert_called_once()
            self.assertIn("не удалось открыть", dlg.status_label.text().lower())
            self.assertIsNone(dlg._busy)

    def test_disabled_plugin_action_ignored(self) -> None:
        td = self._tempdir()
        plugins_dir = os.path.join(td, "plugins")
        state_path = os.path.join(td, "plugins_state.json")
        _write_plugin(plugins_dir, "my-plugin", _manifest("my-plugin"))
        host = self._host()
        dlg = self._dialog(host, plugins_dir, state_path)
        row = dlg._rows["my-plugin"]
        self.assertFalse(row["buttons"]["deck-run"].isEnabled())
        row["buttons"]["deck-run"].click()  # disabled — сигнал не срабатывает
        dlg._on_action("my-plugin", "deck-run")  # прямой вызов тоже игнорируется
        self.assertEqual(host._calls, [])
        host.confirm.assert_not_called()
        self.assertIn("выключен", dlg.status_label.text().lower())
        self.assertIsNone(dlg._busy)

    def test_reload_picks_up_new_plugins_and_shows_errors(self) -> None:
        td = self._tempdir()
        plugins_dir = os.path.join(td, "plugins")
        state_path = os.path.join(td, "plugins_state.json")
        _write_plugin(plugins_dir, "first", _manifest("first"))
        host = self._host()
        dlg = self._dialog(host, plugins_dir, state_path)
        self.assertEqual(list(dlg._rows), ["first"])
        self.assertTrue(dlg.errors_label.isHidden())

        _write_plugin(plugins_dir, "second", _manifest("second"))
        _write_plugin(plugins_dir, "broken", raw_text="{")
        dlg.btn_reload.click()
        self.assertEqual(list(dlg._rows), ["first", "second"])
        self.assertFalse(dlg.errors_label.isHidden())
        self.assertIn("broken", dlg.errors_label.text())
        self.assertIn("ошибок: 1", dlg.status_label.text())

        # удалили битый плагин — ошибка исчезает
        import shutil

        shutil.rmtree(os.path.join(plugins_dir, "broken"))
        dlg._reload()
        self.assertTrue(dlg.errors_label.isHidden())
        self.assertNotIn("ошибок", dlg.status_label.text())
        self.assertEqual(list(dlg._rows), ["first", "second"])

    def test_template_button_creates_plugin(self) -> None:
        td = self._tempdir()
        plugins_dir = os.path.join(td, "plugins")
        state_path = os.path.join(td, "plugins_state.json")
        host = self._host()
        host.ask_text = mock.Mock(return_value="my-new-plugin")
        dlg = self._dialog(host, plugins_dir, state_path)
        # «Пустой шаблон для разработчиков…» живёт в меню «⋯» тулбара (QAction)
        self.assertIn("шаблон", dlg.act_template.text().lower())
        dlg.act_template.trigger()
        host.ask_text.assert_called_once()
        self.assertIn("my-new-plugin", dlg._rows)
        self.assertTrue(os.path.isfile(os.path.join(plugins_dir, "my-new-plugin", "plugin.json")))
        self.assertFalse(PluginStateStore(state_path).is_enabled("my-new-plugin"))
        self.assertIn("Создан шаблон", dlg.status_label.text())
        # отмена диалога — ничего не создаётся
        host.ask_text = mock.Mock(return_value=None)
        dlg.act_template.trigger()
        self.assertEqual(sorted(dlg._rows), ["example-hello", "my-new-plugin"])
        # некорректный id — статус ошибки без падения
        host.ask_text = mock.Mock(return_value="Bad ID!")
        dlg.act_template.trigger()
        self.assertIn("Шаблон не создан", dlg.status_label.text())
        self.assertEqual(sorted(dlg._rows), ["example-hello", "my-new-plugin"])

    def test_open_folder_uses_desktop_services(self) -> None:
        from PySide6.QtCore import QUrl
        from steamdeck_manager.gui import plugins_dialog as pd

        td = self._tempdir()
        plugins_dir = os.path.join(td, "plugins")
        state_path = os.path.join(td, "plugins_state.json")
        _write_plugin(plugins_dir, "my-plugin", _manifest("my-plugin"))
        host = self._host()
        dlg = self._dialog(host, plugins_dir, state_path)
        with mock.patch.object(pd.QDesktopServices, "openUrl", return_value=True) as open_url:
            dlg.btn_open_folder.click()
            open_url.assert_called_once()
            arg = open_url.call_args[0][0]
            self.assertIsInstance(arg, QUrl)
            self.assertEqual(
                os.path.normcase(os.path.normpath(arg.toLocalFile())),
                os.path.normcase(os.path.normpath(os.path.abspath(plugins_dir))),
            )
            self.assertIn("открыта", dlg.status_label.text())


if __name__ == "__main__":
    unittest.main()
