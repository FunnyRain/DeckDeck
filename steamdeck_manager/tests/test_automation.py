"""Unit-тесты автоматизаций: core.automation (правила, хранилище, evaluate, run_action) и AutomationDialog."""

from __future__ import annotations

import json
import os
import tempfile
import types
import unittest
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from steamdeck_manager.core import CommandResult, DeckSSHError
from steamdeck_manager.core.automation import (
    ACTIONS,
    TRIGGERS,
    ActionResult,
    AutomationError,
    AutomationRule,
    AutomationStore,
    TriggeredAction,
    build_action_command,
    default_automations_path,
    describe_action,
    describe_trigger,
    evaluate_rules,
    rule_from_dict,
    rule_to_dict,
    run_action,
    validate_rule,
)
from steamdeck_manager.tests.fakes import RecordingSSH


def _rule(**kwargs) -> AutomationRule:
    """Создать провалидированное правило с разумными значениями по умолчанию."""
    defaults = {
        "id": "r1",
        "name": "Правило",
        "enabled": True,
        "trigger": "on_connect",
        "trigger_params": {},
        "action": "notify_pc",
        "action_params": {"title": "DeckDeck", "text": "Привет"},
        "last_fired_at": 0.0,
    }
    defaults.update(kwargs)
    return validate_rule(AutomationRule(**defaults))


def _ids(triggered) -> list[str]:
    return [item.rule_id for item in triggered]


class AutomationRuleTests(unittest.TestCase):
    def test_validate_and_roundtrip(self) -> None:
        raw = AutomationRule(
            id="  rule-1 ",
            name="  Низкий заряд  ",
            enabled=True,
            trigger=" BATTERY_BELOW ",
            trigger_params={"percent": "20"},
            action=" RUN_DECK_COMMAND ",
            action_params={"command": "  echo 'low battery'  "},
            last_fired_at=123.5,
        )
        rule = validate_rule(raw)
        self.assertEqual(rule.id, "rule-1")
        self.assertEqual(rule.name, "Низкий заряд")
        self.assertEqual(rule.trigger, "battery_below")
        self.assertEqual(rule.trigger_params, {"percent": 20})
        self.assertEqual(rule.action, "run_deck_command")
        self.assertEqual(rule.action_params, {"command": "echo 'low battery'"})
        self.assertEqual(rule.last_fired_at, 123.5)
        # исходное правило не изменилось
        self.assertEqual(raw.name, "  Низкий заряд  ")

        data = rule_to_dict(rule)
        self.assertEqual(data["trigger"], "battery_below")
        self.assertEqual(set(data), {
            "id", "name", "enabled", "trigger", "trigger_params",
            "action", "action_params", "last_fired_at",
        })
        restored = rule_from_dict(json.loads(json.dumps(data, ensure_ascii=False)))
        self.assertEqual(restored, rule)
        self.assertEqual(rule.to_dict(), data)

        # необязательные параметры и значения по умолчанию
        game = _rule(trigger="game_started", trigger_params={}, action="launch_game", action_params={"appid": 620})
        self.assertEqual(game.trigger_params, {"appid": ""})
        self.assertEqual(game.action_params, {"appid": "620"})
        wildcard = _rule(trigger="game_started", trigger_params={"appid": "*"})
        self.assertEqual(wildcard.trigger_params, {"appid": ""})
        sched = _rule(trigger="schedule_interval", trigger_params={"minutes": 5})
        self.assertEqual(sched.trigger_params, {"seconds": 300})
        sched2 = _rule(
            trigger="schedule_interval",
            trigger_params={"seconds": 90, "cooldown_seconds": 30},
        )
        self.assertEqual(sched2.trigger_params, {"seconds": 90, "cooldown_seconds": 30})
        self.assertEqual(_rule(action="sleep_deck", action_params={"x": 1}).action_params, {})
        self.assertEqual(_rule(action="screenshot", action_params=None).action_params, {})
        # percent допускает дробное значение
        frac = _rule(trigger="battery_above", trigger_params={"percent": 80.5})
        self.assertEqual(frac.trigger_params, {"percent": 80.5})
        self.assertEqual(len(TRIGGERS), 6)
        self.assertEqual(len(ACTIONS), 5)

    def test_validation_errors(self) -> None:
        bad_cases = [
            {"name": "   "},
            {"name": "x" * 201},
            {"trigger": "on_boot"},
            {"action": "format_disk"},
            {"trigger": "battery_below", "trigger_params": {}},
            {"trigger": "battery_below", "trigger_params": {"percent": 101}},
            {"trigger": "battery_below", "trigger_params": {"percent": -1}},
            {"trigger": "battery_below", "trigger_params": {"percent": True}},
            {"trigger": "battery_below", "trigger_params": {"percent": "abc"}},
            {"trigger": "battery_below", "trigger_params": {"percent": float("nan")}},
            {"trigger": "battery_above", "trigger_params": {"percent": None}},
            {"trigger": "game_started", "trigger_params": {"appid": "12a"}},
            {"trigger": "game_started", "trigger_params": {"appid": True}},
            {"trigger": "schedule_interval", "trigger_params": {}},
            {"trigger": "schedule_interval", "trigger_params": {"seconds": 0}},
            {"trigger": "schedule_interval", "trigger_params": {"seconds": -5}},
            {"trigger": "on_connect", "trigger_params": {"cooldown_seconds": -1}},
            {"trigger": "on_connect", "trigger_params": {"cooldown_seconds": "abc"}},
            {"action": "run_deck_command", "action_params": {"command": ""}},
            {"action": "run_deck_command", "action_params": {"command": "   "}},
            {"action": "run_deck_command", "action_params": {"command": 42}},
            {"action": "run_deck_command", "action_params": {"command": "echo\x00x"}},
            {"action": "run_deck_command", "action_params": {"command": "x" * 4001}},
            {"action": "launch_game", "action_params": {}},
            {"action": "launch_game", "action_params": {"appid": "abc"}},
            {"action": "launch_game", "action_params": {"appid": "620; rm -rf /"}},
            {"action": "launch_game", "action_params": {"appid": True}},
            {"action": "notify_pc", "action_params": {}},
            {"action": "notify_pc", "action_params": {"title": "  ", "text": " "}},
            {"action": "notify_pc", "action_params": {"title": 1, "text": "x"}},
        ]
        for changes in bad_cases:
            with self.subTest(changes=changes):
                with self.assertRaises(AutomationError):
                    _rule(**changes)
        with self.assertRaises(AutomationError):
            validate_rule("not a rule")  # type: ignore[arg-type]
        with self.assertRaises(AutomationError):
            rule_from_dict([])
        with self.assertRaises(AutomationError):
            rule_from_dict({"name": "no id"})
        with self.assertRaises(AutomationError):
            rule_from_dict({"id": "x", "name": "bad", "trigger": "nope", "action": "sleep_deck"})

    def test_descriptions(self) -> None:
        self.assertEqual(describe_trigger(_rule(trigger="on_connect")), "При подключении к Deck")
        self.assertEqual(describe_trigger(_rule(trigger="battery_below", trigger_params={"percent": 15})), "Заряд ниже 15%")
        self.assertEqual(describe_trigger(_rule(trigger="battery_above", trigger_params={"percent": 80})), "Заряд выше 80%")
        self.assertEqual(describe_trigger(_rule(trigger="game_started")), "Запуск любой игры")
        self.assertEqual(describe_trigger(_rule(trigger="game_started", trigger_params={"appid": "620"})), "Запуск игры 620")
        self.assertEqual(describe_trigger(_rule(trigger="schedule_interval", trigger_params={"seconds": 300})), "Каждые 5 мин")
        self.assertIn("не чаще раза в 30 с", describe_trigger(_rule(trigger_params={"cooldown_seconds": 30})))
        self.assertIn("echo hi", describe_action(_rule(action="run_deck_command", action_params={"command": "echo hi"})))
        self.assertIn("620", describe_action(_rule(action="launch_game", action_params={"appid": "620"})))
        self.assertIn("Заголовок", describe_action(_rule(action="notify_pc", action_params={"title": "Заголовок", "text": "Текст"})))
        self.assertEqual(describe_action(_rule(action="sleep_deck")), "Перевести Deck в сон")


class AutomationStoreTests(unittest.TestCase):
    def test_crud_and_persistence(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, "nested", "automations.json")
            store = AutomationStore(path)
            self.assertEqual(store.list_rules(), [])
            self.assertIsNone(store.get_rule("missing"))

            r1 = store.add_rule(
                AutomationRule(
                    name="  Уведомить  ",
                    trigger="on_connect",
                    action="notify_pc",
                    action_params={"title": "Deck", "text": "Подключено"},
                )
            )
            self.assertTrue(r1.id)
            self.assertTrue(r1.enabled)
            self.assertEqual(r1.name, "Уведомить")

            r2 = store.add_rule(
                AutomationRule(
                    id="low-batt",
                    name="Низкий заряд",
                    trigger="battery_below",
                    trigger_params={"percent": 15},
                    action="sleep_deck",
                )
            )
            self.assertEqual(r2.id, "low-batt")
            self.assertEqual([r.id for r in store.list_rules()], [r1.id, "low-batt"])
            self.assertEqual(store.get_rule("low-batt").action, "sleep_deck")

            # добавление с существующим id запрещено
            with self.assertRaises(AutomationError):
                store.add_rule(AutomationRule(id="low-batt", name="Дубль", action="sleep_deck"))

            # обновление существующего правила через save_rule (upsert)
            updated = AutomationRule(
                id=r1.id,
                name="Уведомить (изм.)",
                enabled=False,
                trigger="on_disconnect",
                action="launch_game",
                action_params={"appid": "620"},
                last_fired_at=1700000000.0,
            )
            saved = store.save_rule(updated)
            self.assertEqual(saved.name, "Уведомить (изм.)")
            self.assertFalse(saved.enabled)
            self.assertEqual(store.get_rule(r1.id).trigger, "on_disconnect")
            self.assertEqual(len(store.list_rules()), 2)

            # новый id присваивается при сохранении правила без id
            auto = store.save_rule(AutomationRule(name="Авто", action="screenshot"))
            self.assertTrue(auto.id)
            self.assertEqual(len(store.list_rules()), 3)

            # переключение enabled
            self.assertTrue(store.set_enabled("low-batt", False))
            self.assertFalse(store.get_rule("low-batt").enabled)
            self.assertFalse(store.set_enabled("нет-такого", True))

            # last_fired_at
            self.assertTrue(store.record_fired("low-batt", 1700000123.5))
            self.assertEqual(store.get_rule("low-batt").last_fired_at, 1700000123.5)
            self.assertFalse(store.record_fired("нет-такого", 1.0))
            with self.assertRaises(AutomationError):
                store.record_fired("low-batt", -5)
            self.assertIs(AutomationStore.mark_fired, AutomationStore.record_fired)
            self.assertTrue(store.mark_fired("low-batt", 1700000150.0))
            self.assertEqual(store.get_rule("low-batt").last_fired_at, 1700000150.0)
            changed = store.record_triggered(
                [
                    TriggeredAction("low-batt", "Низкий заряд", "sleep_deck", {}, 1700000200.0),
                    TriggeredAction("нет-такого", "x", "sleep_deck", {}, 1.0),
                ]
            )
            self.assertEqual(changed, 1)
            self.assertEqual(store.get_rule("low-batt").last_fired_at, 1700000200.0)
            self.assertEqual(store.record_triggered([]), 0)

            # файл версионирован и читается новым экземпляром
            with open(path, "r", encoding="utf-8") as fh:
                raw = json.load(fh)
            self.assertEqual(raw["version"], AutomationStore.FORMAT_VERSION)
            self.assertEqual(len(raw["rules"]), 3)
            self.assertEqual(
                [f for f in os.listdir(os.path.dirname(path)) if f.endswith(".tmp")], []
            )
            store2 = AutomationStore(path)
            self.assertEqual(
                [r.id for r in store2.list_rules()], [r1.id, "low-batt", auto.id]
            )
            self.assertFalse(store2.get_rule("low-batt").enabled)
            self.assertEqual(store2.get_rule("low-batt").last_fired_at, 1700000200.0)
            self.assertEqual(store2.get_rule(r1.id).action_params, {"appid": "620"})

            # удаление
            self.assertTrue(store2.delete_rule(r1.id))
            self.assertFalse(store2.delete_rule(r1.id))
            self.assertIsNone(store2.get_rule(r1.id))
            self.assertEqual([r.id for r in store2.list_rules()], ["low-batt", auto.id])

    def test_corrupt_and_invalid_records(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, "automations.json")
            store = AutomationStore(path)

            with open(path, "w", encoding="utf-8") as fh:
                fh.write("{broken json")
            self.assertEqual(store.list_rules(), [])

            with open(path, "w", encoding="utf-8") as fh:
                json.dump({"version": 1, "rules": "nope"}, fh)
            self.assertEqual(store.list_rules(), [])

            good = rule_to_dict(_rule(id="ok", name="Хорошее"))
            payload = {
                "version": 1,
                "rules": [
                    good,
                    "junk",
                    {"id": "bad-trigger", "name": "x", "trigger": "nope", "action": "sleep_deck"},
                    {"id": "ok", "name": "Дубль id", "trigger": "on_connect", "action": "sleep_deck"},
                    {"name": "без id", "trigger": "on_connect", "action": "sleep_deck"},
                    {"id": "bad-command", "name": "x", "trigger": "on_connect",
                     "action": "run_deck_command", "action_params": {"command": ""}},
                ],
            }
            with open(path, "w", encoding="utf-8") as fh:
                json.dump(payload, fh, ensure_ascii=False)
            rules = store.list_rules()
            self.assertEqual([r.id for r in rules], ["ok"])
            self.assertEqual(rules[0].name, "Хорошее")

            # старый формат — просто список правил
            with open(path, "w", encoding="utf-8") as fh:
                json.dump([good], fh, ensure_ascii=False)
            self.assertEqual([r.id for r in store.list_rules()], ["ok"])

    def test_default_path(self) -> None:
        with mock.patch.dict(os.environ, {"APPDATA": r"C:\FakeAppData"}):
            path = default_automations_path()
        self.assertEqual(path, os.path.join(r"C:\FakeAppData", "SteamDeckManager", "automations.json"))


class EvaluateRulesTests(unittest.TestCase):
    def test_connect_disconnect_and_disabled(self) -> None:
        rules = [
            _rule(id="c1", name="Connect", trigger="on_connect",
                  action="notify_pc", action_params={"title": "Hi", "text": "Deck"}),
            _rule(id="d1", name="Disconnect", trigger="on_disconnect", action="sleep_deck"),
            _rule(id="off", name="Disabled", enabled=False, trigger="on_connect", action="screenshot"),
            _rule(id="g1", name="Game", trigger="game_started", action="sleep_deck"),
        ]
        ctx: dict = {"now": 1000.0}
        triggered = evaluate_rules(rules, {"type": "connect"}, ctx)
        self.assertEqual(_ids(triggered), ["c1"])
        item = triggered[0]
        self.assertEqual(item.rule_name, "Connect")
        self.assertEqual(item.action, "notify_pc")
        self.assertEqual(item.params, {"title": "Hi", "text": "Deck"})
        self.assertEqual(item.fired_at, 1000.0)
        self.assertEqual(ctx["last_fired"]["c1"], 1000.0)
        # правила не мутируются
        self.assertEqual(rules[0].last_fired_at, 0.0)
        # params — копия
        item.params["title"] = "Изменено"
        again = evaluate_rules(rules, {"type": "connect"}, {"now": 1001.0})
        self.assertEqual(again[0].params["title"], "Hi")

        self.assertEqual(_ids(evaluate_rules(rules, {"type": "disconnect"}, ctx)), ["d1"])
        self.assertEqual(evaluate_rules(rules, {"type": "connect"}, ctx)[0].rule_id, "c1")

        # некорректные события
        self.assertEqual(evaluate_rules(rules, None, ctx), [])
        self.assertEqual(evaluate_rules(rules, {}, ctx), [])
        self.assertEqual(evaluate_rules(rules, {"type": 123}, ctx), [])
        self.assertEqual(evaluate_rules(None, {"type": "connect"}, None), [])
        # context=None не падает
        self.assertEqual(_ids(evaluate_rules(rules, {"type": "connect"})), ["c1"])
        # события других типов не запускают connect/disconnect
        self.assertEqual(evaluate_rules(rules, {"type": "tick"}, ctx), [])

    def test_battery_crossing_only(self) -> None:
        rules = [
            _rule(id="below20", name="Ниже 20", trigger="battery_below", trigger_params={"percent": 20}),
            _rule(id="above80", name="Выше 80", trigger="battery_above", trigger_params={"percent": 80}),
        ]
        ctx: dict = {}

        # первое измерение только запоминается — без срабатывания
        self.assertEqual(evaluate_rules(rules, {"type": "battery", "percent": 25, "charging": False}, ctx), [])
        self.assertEqual(ctx["battery_prev"], 25.0)
        self.assertFalse(ctx["battery_charging"])

        # пересечение порога 20 сверху вниз
        out = evaluate_rules(rules, {"type": "battery", "percent": 19, "charging": False}, ctx)
        self.assertEqual(_ids(out), ["below20"])
        self.assertEqual(ctx["battery_prev"], 19.0)

        # повторные опросы ниже порога не срабатывают
        for percent, charging in ((18, False), (15, True), (10, True), (5, False), (19, False), (19.5, True)):
            self.assertEqual(
                evaluate_rules(rules, {"type": "battery", "percent": percent, "charging": charging}, ctx),
                [],
                f"повторное срабатывание при {percent}%",
            )
        self.assertTrue(ctx["battery_charging"])

        # подъём до 20 (не выше 80) — без срабатывания
        self.assertEqual(evaluate_rules(rules, {"type": "battery", "percent": 20}, ctx), [])
        self.assertEqual(evaluate_rules(rules, {"type": "battery", "percent": 79.9}, ctx), [])
        # пересечение 80 снизу вверх (ровно 80 — уже срабатывание)
        out = evaluate_rules(rules, {"type": "battery", "percent": 80, "charging": True}, ctx)
        self.assertEqual(_ids(out), ["above80"])
        # повторные опросы выше порога не срабатывают
        for percent in (80, 85, 100, 95, 80.5):
            self.assertEqual(evaluate_rules(rules, {"type": "battery", "percent": percent}, ctx), [])
        # падение ниже 80, но выше 20 — без срабатывания; затем ниже 20 — снова below20
        self.assertEqual(evaluate_rules(rules, {"type": "battery", "percent": 79}, ctx), [])
        out = evaluate_rules(rules, {"type": "battery", "percent": 19.9}, ctx)
        self.assertEqual(_ids(out), ["below20"])

        # некорректный процент не меняет сохранённое состояние
        prev = ctx["battery_prev"]
        self.assertEqual(evaluate_rules(rules, {"type": "battery", "percent": 150}, ctx), [])
        self.assertEqual(evaluate_rules(rules, {"type": "battery", "percent": "abc"}, ctx), [])
        self.assertEqual(evaluate_rules(rules, {"type": "battery"}, ctx), [])
        self.assertEqual(ctx["battery_prev"], prev)

    def test_battery_boundaries_both_directions(self) -> None:
        rules = [
            _rule(id="below", name="Ниже 20", trigger="battery_below", trigger_params={"percent": 20}),
            _rule(id="above", name="Выше 20", trigger="battery_above", trigger_params={"percent": 20}),
        ]
        ctx: dict = {}
        evaluate_rules(rules, {"type": "battery", "percent": 20}, ctx)  # первое значение = 20
        self.assertEqual(ctx["battery_prev"], 20.0)
        # 20 → 19: строгое пересечение вниз
        self.assertEqual(_ids(evaluate_rules(rules, {"type": "battery", "percent": 19}, ctx)), ["below"])
        # 19 → 20: пересечение вверх (ровно порог)
        self.assertEqual(_ids(evaluate_rules(rules, {"type": "battery", "percent": 20}, ctx)), ["above"])
        # 20 → 20: без изменений
        self.assertEqual(evaluate_rules(rules, {"type": "battery", "percent": 20}, ctx), [])
        # 20 → 19: снова вниз (правило перевзведено)
        self.assertEqual(_ids(evaluate_rules(rules, {"type": "battery", "percent": 19}, ctx)), ["below"])
        # 19 → 20 → 21: выше срабатывает только на пересечении
        self.assertEqual(_ids(evaluate_rules(rules, {"type": "battery", "percent": 20}, ctx)), ["above"])
        self.assertEqual(evaluate_rules(rules, {"type": "battery", "percent": 21}, ctx), [])

    def test_game_launched_matching(self) -> None:
        rules = [
            _rule(id="specific", trigger="game_started", trigger_params={"appid": "620"}),
            _rule(id="any", trigger="game_started", trigger_params={}),
            _rule(id="wild", trigger="game_started", trigger_params={"appid": "*"}),
        ]
        ctx = {"now": 10.0}
        self.assertEqual(
            _ids(evaluate_rules(rules, {"type": "game_launched", "appid": "620"}, ctx)),
            ["specific", "any", "wild"],
        )
        self.assertEqual(
            _ids(evaluate_rules(rules, {"type": "game_launched", "appid": "570"}, ctx)),
            ["any", "wild"],
        )
        self.assertEqual(
            _ids(evaluate_rules(rules, {"type": "game_launched", "appid": 570}, ctx)),
            ["any", "wild"],
        )
        # без appid события игра не считается запущенной
        self.assertEqual(evaluate_rules(rules, {"type": "game_launched", "appid": ""}, ctx), [])
        self.assertEqual(evaluate_rules(rules, {"type": "game_launched"}, ctx), [])
        self.assertEqual(evaluate_rules(rules, {"type": "connect"}, ctx), [])

    def test_schedule_interval(self) -> None:
        rule = _rule(
            id="sched",
            trigger="schedule_interval",
            trigger_params={"seconds": 60},
            action="notify_pc",
            action_params={"text": "tick"},
        )
        ctx: dict = {"now": 1000.0}
        self.assertEqual(_ids(evaluate_rules([rule], {"type": "tick"}, ctx)), ["sched"])
        self.assertEqual(ctx["last_fired"]["sched"], 1000.0)
        ctx["now"] = 1059.0
        self.assertEqual(evaluate_rules([rule], {"type": "tick"}, ctx), [])
        ctx["now"] = 1060.0
        self.assertEqual(_ids(evaluate_rules([rule], {"type": "tick"}, ctx)), ["sched"])
        ctx["now"] = 1061.0
        self.assertEqual(evaluate_rules([rule], {"type": "tick"}, ctx), [])
        # другие события не запускают таймер
        ctx["now"] = 5000.0
        self.assertEqual(evaluate_rules([rule], {"type": "connect"}, ctx), [])
        # последнее срабатывание из правила (без context) тоже учитывается
        persisted = _rule(
            id="sched2",
            trigger="schedule_interval",
            trigger_params={"seconds": 60},
            last_fired_at=2000.0,
        )
        self.assertEqual(evaluate_rules([persisted], {"type": "tick"}, {"now": 2010.0}), [])
        self.assertEqual(
            _ids(evaluate_rules([persisted], {"type": "tick"}, {"now": 2060.0})), ["sched2"]
        )
        # новый context: первое срабатывание сразу (last_fired_at=0)
        self.assertEqual(
            _ids(evaluate_rules([rule], {"type": "tick"}, {"now": 1.0})), ["sched"]
        )

    def test_cooldown(self) -> None:
        rule = _rule(
            id="cd",
            trigger="on_connect",
            trigger_params={"cooldown_seconds": 30},
        )
        ctx: dict = {"now": 100.0}
        self.assertEqual(_ids(evaluate_rules([rule], {"type": "connect"}, ctx)), ["cd"])
        ctx["now"] = 110.0
        self.assertEqual(evaluate_rules([rule], {"type": "connect"}, ctx), [])
        ctx["now"] = 129.9
        self.assertEqual(evaluate_rules([rule], {"type": "connect"}, ctx), [])
        ctx["now"] = 130.0
        self.assertEqual(_ids(evaluate_rules([rule], {"type": "connect"}, ctx)), ["cd"])

        # сохранённое last_fired_at правила ограничивает и новый context
        persisted = _rule(
            id="cd2",
            trigger="on_connect",
            trigger_params={"cooldown_seconds": 30},
            last_fired_at=500.0,
        )
        self.assertEqual(evaluate_rules([persisted], {"type": "connect"}, {"now": 510.0}), [])
        self.assertEqual(_ids(evaluate_rules([persisted], {"type": "connect"}, {"now": 530.0})), ["cd2"])

        # без cooldown правило срабатывает на каждое событие
        no_cd = _rule(id="free", trigger="on_connect")
        ctx2: dict = {"now": 100.0}
        self.assertEqual(_ids(evaluate_rules([no_cd], {"type": "connect"}, ctx2)), ["free"])
        ctx2["now"] = 100.1
        self.assertEqual(_ids(evaluate_rules([no_cd], {"type": "connect"}, ctx2)), ["free"])
        self.assertEqual(ctx2["last_fired"]["free"], 100.1)

    def test_trigger_and_action_combinations(self) -> None:
        # несколько правил на одно событие — порядок сохраняется
        rules = [
            _rule(id="a", name="A", trigger="on_connect", action="notify_pc", action_params={"title": "A", "text": "1"}),
            _rule(id="b", name="B", trigger="on_connect", action="screenshot"),
        ]
        out = evaluate_rules(rules, {"type": "connect"}, {"now": 5.0})
        self.assertEqual(_ids(out), ["a", "b"])
        self.assertEqual(out[1].action, "screenshot")
        self.assertEqual(out[1].params, {})
        # правило с неизвестным действием (создано в обход валидации) пропускается
        broken = AutomationRule(id="broken", name="Broken", trigger="on_connect", action="unknown")
        self.assertEqual(evaluate_rules([broken], {"type": "connect"}, {"now": 5.0}), [])


class RunActionTests(unittest.TestCase):
    def test_run_deck_command(self) -> None:
        ssh = RecordingSSH([CommandResult("cmd", "hello", "", 0)])
        res = run_action(ssh, "run_deck_command", {"command": "echo 'hi there'"})
        self.assertIsInstance(res, ActionResult)
        self.assertTrue(res.ok)
        self.assertEqual(res.exit_code, 0)
        self.assertEqual(res.stdout, "hello")
        self.assertEqual(res.message, "")
        self.assertEqual(ssh.calls, ["echo 'hi there'"])
        self.assertEqual(ssh.commands[0][1], 30.0)

        # пользовательский таймаут
        ssh_t = RecordingSSH()
        self.assertTrue(run_action(ssh_t, "run_deck_command", {"command": "uptime"}, timeout=5.0).ok)
        self.assertEqual(ssh_t.commands[0][1], 5.0)

        # ненулевой код возврата
        ssh_fail = RecordingSSH([CommandResult("cmd", "", "boom", 2)])
        res = run_action(ssh_fail, "run_deck_command", {"command": "false"})
        self.assertFalse(res.ok)
        self.assertEqual(res.exit_code, 2)
        self.assertEqual(res.stderr, "boom")
        self.assertIn("boom", res.message)

        # ошибка ssh пробрасывается
        ssh_err = RecordingSSH([DeckSSHError("timeout")])
        with self.assertRaises(DeckSSHError):
            run_action(ssh_err, "run_deck_command", {"command": "x"})

        # нет подключения
        res = run_action(None, "run_deck_command", {"command": "x"})
        self.assertFalse(res.ok)
        self.assertIn("Нет подключения", res.message)

        # пустая команда — ошибка валидации
        with self.assertRaises(AutomationError):
            run_action(None, "run_deck_command", {"command": "   "})
        with self.assertRaises(AutomationError):
            run_action(None, "run_deck_command", {})

    def test_launch_game_uses_steam_uri(self) -> None:
        ssh = RecordingSSH()
        res = run_action(ssh, "launch_game", {"appid": "620"})
        self.assertTrue(res.ok)
        self.assertEqual(len(ssh.calls), 1)
        command = ssh.calls[0]
        self.assertTrue(command.startswith("steam "))
        self.assertIn("steam://rungameid/620", command)
        self.assertEqual(ssh.commands[0][1], 30.0)
        self.assertEqual(
            build_action_command("launch_game", {"appid": "620"}),
            "steam steam://rungameid/620",
        )
        for bad in ("../etc", "620; rm -rf /", "", "abc", True):
            with self.subTest(appid=bad):
                with self.assertRaises(AutomationError):
                    run_action(RecordingSSH(), "launch_game", {"appid": bad})

    def test_sleep_and_screenshot(self) -> None:
        ssh = RecordingSSH()
        res = run_action(ssh, "sleep_deck", {})
        self.assertTrue(res.ok)
        self.assertEqual(ssh.calls, ["systemctl suspend"])
        self.assertEqual(ssh.commands[0][1], 30.0)

        ssh2 = RecordingSSH()
        res = run_action(ssh2, "screenshot", {})
        self.assertTrue(res.ok)
        self.assertIn("xdotool key -- Print", ssh2.calls[0])
        self.assertIn("DISPLAY=:0", ssh2.calls[0])

        res = run_action(None, "sleep_deck", {})
        self.assertFalse(res.ok)
        self.assertIn("Нет подключения", res.message)

    def test_notify_pc(self) -> None:
        calls: list[tuple[str, str]] = []
        res = run_action(
            None,
            "notify_pc",
            {"title": " Deck ", "text": " Low battery "},
            notify_cb=lambda title, text: calls.append((title, text)),
        )
        self.assertTrue(res.ok)
        self.assertEqual(calls, [("Deck", "Low battery")])

        # без callback — не падает, ok=False
        res = run_action(None, "notify_pc", {"title": "T", "text": "X"}, notify_cb=None)
        self.assertFalse(res.ok)
        self.assertTrue(res.message)

        def broken(title: str, text: str) -> None:
            raise RuntimeError("tray broken")

        res = run_action(None, "notify_pc", {"title": "T", "text": "X"}, notify_cb=broken)
        self.assertFalse(res.ok)
        self.assertIn("tray broken", res.message)

        with self.assertRaises(AutomationError):
            run_action(None, "notify_pc", {"title": " ", "text": ""}, notify_cb=lambda t, x: None)

    def test_unknown_action(self) -> None:
        with self.assertRaises(AutomationError):
            run_action(None, "format_disk", {})
        with self.assertRaises(AutomationError):
            build_action_command("notify_pc", {"text": "x"})
        with self.assertRaises(AutomationError):
            run_action(None, "run_deck_command", {"command": "x"}, timeout=0)


class AutomationDialogTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        try:
            from PySide6.QtWidgets import QApplication
        except Exception as exc:  # pragma: no cover
            raise unittest.SkipTest(f"PySide6 недоступен: {exc}")
        cls.app = QApplication.instance() or QApplication(["deckdeck-automation-test"])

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
            _calls=calls,
        )

    def _temp_store(self) -> tuple[tempfile.TemporaryDirectory, AutomationStore]:
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        return td, AutomationStore(os.path.join(td.name, "automations.json"))

    def _dialog(self, host, store):
        from steamdeck_manager.gui.automation_dialog import AutomationDialog

        dlg = AutomationDialog(None, host, store=store)
        self.addCleanup(dlg.deleteLater)
        self.addCleanup(dlg.close)
        return dlg

    def test_lists_rules_and_toggles_enabled(self) -> None:
        _td, store = self._temp_store()
        r1 = store.add_rule(
            AutomationRule(
                name="Уведомить о подключении",
                trigger="on_connect",
                action="notify_pc",
                action_params={"title": "Deck", "text": "Подключено"},
                last_fired_at=1700000000.0,
            )
        )
        r2 = store.add_rule(
            AutomationRule(
                name="Сон при низком заряде",
                enabled=False,
                trigger="battery_below",
                trigger_params={"percent": 15},
                action="sleep_deck",
            )
        )
        host = self._host()
        dlg = self._dialog(host, store)
        self.assertEqual(set(dlg._rows), {r1.id, r2.id})
        row1 = dlg._rows[r1.id]
        row2 = dlg._rows[r2.id]
        self.assertTrue(row1["check"].isChecked())
        self.assertFalse(row2["check"].isChecked())
        self.assertEqual(row1["chip"]._text, "Активно")
        self.assertEqual(row2["chip"]._text, "Выключено")
        self.assertIn("При подключении к Deck", row1["desc"].text())
        self.assertIn("Уведомление на ПК", row1["desc"].text())
        self.assertIn("Заряд ниже 15%", row2["desc"].text())
        self.assertIn("Перевести Deck в сон", row2["desc"].text())
        self.assertIn("Последнее срабатывание", row1["meta"].text())
        self.assertIn("Ещё не срабатывало", row2["meta"].text())
        # локальный список работает без сети
        self.assertEqual(host._calls, [])
        self.assertEqual(dlg.status_label.text(), f"Правил: {len(dlg._rules)}")

        # выключаем правило чекбоксом
        row1["check"].setChecked(False)
        self.assertFalse(store.get_rule(r1.id).enabled)
        self.assertEqual(dlg._rows[r1.id]["chip"]._text, "Выключено")
        self.assertIn("выключено", dlg.status_label.text())
        # включаем обратно
        dlg._rows[r1.id]["check"].setChecked(True)
        self.assertTrue(store.get_rule(r1.id).enabled)
        self.assertEqual(dlg._rows[r1.id]["chip"]._text, "Активно")
        # включаем второе и проверяем сохранение на диск
        dlg._rows[r2.id]["check"].setChecked(True)
        self.assertTrue(AutomationStore(store.path).get_rule(r2.id).enabled)

    def test_add_rule_validation_and_save(self) -> None:
        _td, store = self._temp_store()
        host = self._host()
        dlg = self._dialog(host, store)
        self.assertTrue(dlg.editor.isHidden())
        dlg.btn_add.click()
        self.assertFalse(dlg.editor.isHidden())
        # значения по умолчанию: on_connect → notify_pc
        self.assertEqual(dlg.combo_trigger.currentData(), "on_connect")
        self.assertEqual(dlg.combo_action.currentData(), "notify_pc")
        self.assertTrue(dlg.trigger_percent_row.isHidden())
        self.assertTrue(dlg.trigger_appid_row.isHidden())
        self.assertTrue(dlg.trigger_seconds_row.isHidden())
        self.assertFalse(dlg.action_notify_row.isHidden())
        self.assertTrue(dlg.action_command_row.isHidden())

        # пустое название — ошибка, правило не сохраняется
        dlg.btn_save_rule.click()
        self.assertFalse(dlg.edit_error_label.isHidden())
        self.assertTrue(dlg.edit_error_label.text())
        self.assertEqual(store.list_rules(), [])

        # заполняем: battery_below 25 → run_deck_command
        dlg.edit_name.setText("  Низкий заряд  ")
        dlg.combo_trigger.setCurrentIndex(dlg.combo_trigger.findData("battery_below"))
        self.assertFalse(dlg.trigger_percent_row.isHidden())
        self.assertTrue(dlg.trigger_appid_row.isHidden())
        dlg.edit_trigger_percent.setValue(25)
        dlg.combo_action.setCurrentIndex(dlg.combo_action.findData("run_deck_command"))
        self.assertFalse(dlg.action_command_row.isHidden())
        self.assertTrue(dlg.action_notify_row.isHidden())
        dlg.edit_action_command.setText("  notify-send 'Low battery'  ")
        dlg.btn_save_rule.click()

        rules = store.list_rules()
        self.assertEqual(len(rules), 1)
        saved = rules[0]
        self.assertTrue(saved.id)
        self.assertEqual(saved.name, "Низкий заряд")
        self.assertTrue(saved.enabled)
        self.assertEqual(saved.trigger, "battery_below")
        self.assertEqual(saved.trigger_params, {"percent": 25})
        self.assertEqual(saved.action, "run_deck_command")
        self.assertEqual(saved.action_params, {"command": "notify-send 'Low battery'"})
        self.assertTrue(dlg.editor.isHidden())
        self.assertIn(saved.id, dlg._rows)
        self.assertIn("Заряд ниже 25%", dlg._rows[saved.id]["desc"].text())
        self.assertIn("notify-send 'Low battery'", dlg._rows[saved.id]["desc"].text())
        self.assertIn("сохранено", dlg.status_label.text())

        # пустая команда для run_deck_command — ошибка валидации
        dlg.btn_add.click()
        dlg.edit_name.setText("Без команды")
        dlg.combo_action.setCurrentIndex(dlg.combo_action.findData("run_deck_command"))
        dlg.edit_action_command.setText("   ")
        dlg.btn_save_rule.click()
        self.assertFalse(dlg.edit_error_label.isHidden())
        self.assertEqual(len(store.list_rules()), 1)

        # загрузка приложения: game_started c AppID → launch_game
        dlg.edit_name.setText("Запуск игры")
        dlg.combo_trigger.setCurrentIndex(dlg.combo_trigger.findData("game_started"))
        self.assertFalse(dlg.trigger_appid_row.isHidden())
        self.assertTrue(dlg.trigger_percent_row.isHidden())
        dlg.edit_trigger_appid.setText("620")
        dlg.combo_action.setCurrentIndex(dlg.combo_action.findData("launch_game"))
        self.assertFalse(dlg.action_appid_row.isHidden())
        dlg.edit_action_appid.setText("620")
        dlg.btn_save_rule.click()
        rules = store.list_rules()
        self.assertEqual(len(rules), 2)
        game = rules[1]
        self.assertEqual(game.trigger, "game_started")
        self.assertEqual(game.trigger_params, {"appid": "620"})
        self.assertEqual(game.action, "launch_game")
        self.assertEqual(game.action_params, {"appid": "620"})
        self.assertTrue(dlg.editor.isHidden())
        self.assertEqual(len(dlg._rows), 2)

    def test_edit_rule_keeps_id_enabled_and_last_fired(self) -> None:
        _td, store = self._temp_store()
        rule = store.add_rule(
            AutomationRule(
                id="edit-me",
                name="Старое имя",
                enabled=False,
                trigger="game_started",
                trigger_params={"appid": "620"},
                action="launch_game",
                action_params={"appid": "620"},
                last_fired_at=1700000500.0,
            )
        )
        host = self._host()
        dlg = self._dialog(host, store)
        dlg._start_edit(rule.id)
        self.assertFalse(dlg.editor.isHidden())
        self.assertEqual(dlg.edit_name.text(), "Старое имя")
        self.assertEqual(dlg.combo_trigger.currentData(), "game_started")
        self.assertEqual(dlg.edit_trigger_appid.text(), "620")
        self.assertEqual(dlg.combo_action.currentData(), "launch_game")
        self.assertEqual(dlg.edit_action_appid.text(), "620")

        dlg.edit_name.setText("Новое имя")
        dlg.combo_trigger.setCurrentIndex(dlg.combo_trigger.findData("battery_above"))
        dlg.edit_trigger_percent.setValue(80)
        dlg.combo_action.setCurrentIndex(dlg.combo_action.findData("notify_pc"))
        dlg.edit_action_title.setText("Заряд")
        dlg.edit_action_text.setText("Батарея заряжена")
        dlg.btn_save_rule.click()

        rules = store.list_rules()
        self.assertEqual(len(rules), 1)
        saved = rules[0]
        self.assertEqual(saved.id, "edit-me")
        self.assertEqual(saved.name, "Новое имя")
        self.assertFalse(saved.enabled)  # сохранено исходное состояние
        self.assertEqual(saved.last_fired_at, 1700000500.0)
        self.assertEqual(saved.trigger, "battery_above")
        self.assertEqual(saved.trigger_params, {"percent": 80})
        self.assertEqual(saved.action, "notify_pc")
        self.assertEqual(saved.action_params, {"title": "Заряд", "text": "Батарея заряжена"})
        self.assertTrue(dlg.editor.isHidden())
        self.assertEqual(dlg._rows["edit-me"]["rule"].name, "Новое имя")

        # отмена редактирования ничего не меняет
        dlg._start_edit("edit-me")
        dlg.edit_name.setText("Отменённое имя")
        dlg._cancel_editor()
        self.assertTrue(dlg.editor.isHidden())
        self.assertEqual(store.get_rule("edit-me").name, "Новое имя")

    def test_delete_rule(self) -> None:
        _td, store = self._temp_store()
        rule = store.add_rule(AutomationRule(name="Удалить меня", action="screenshot"))
        host = self._host()
        dlg = self._dialog(host, store)
        host.confirm.return_value = False
        dlg._delete_rule(rule.id)
        host.confirm.assert_called_once()
        self.assertIsNotNone(store.get_rule(rule.id))
        self.assertIn(rule.id, dlg._rows)

        host.confirm.return_value = True
        dlg._delete_rule(rule.id)
        self.assertIsNone(store.get_rule(rule.id))
        self.assertEqual(dlg._rows, {})
        self.assertIn("удалено", dlg.status_label.text())
        self.assertEqual(dlg._rules, [])

    def test_run_notify_rule_offline(self) -> None:
        _td, store = self._temp_store()
        rule = store.add_rule(
            AutomationRule(
                name="Привет",
                trigger="on_connect",
                action="notify_pc",
                action_params={"title": "DeckDeck", "text": "Deck подключён"},
            )
        )
        host = self._host(connected=False)
        dlg = self._dialog(host, store)
        dlg._run_rule(rule.id)
        host.notify.assert_called_once_with("DeckDeck", "Deck подключён")
        self.assertEqual(host._calls, [])
        self.assertIn("уведомление отправлено", dlg.status_label.text())

        # ошибка уведомления отображается в статусе
        host.notify = mock.Mock(side_effect=RuntimeError("no tray"))
        dlg._run_rule(rule.id)
        self.assertIn("no tray", dlg.status_label.text())
        self.assertIn("ошибка", dlg.status_label.text().lower())

    def test_run_deck_action_connected_and_disconnected(self) -> None:
        _td, store = self._temp_store()
        rule = store.add_rule(
            AutomationRule(
                name="Команда",
                trigger="on_connect",
                action="run_deck_command",
                action_params={"command": "echo hi"},
            )
        )
        host = self._host(connected=False)
        dlg = self._dialog(host, store)
        # без подключения действие на Deck не запускается
        dlg._run_rule(rule.id)
        self.assertEqual(host._calls, [])
        self.assertIn("Нет подключения", dlg.status_label.text())
        host.require_connection.assert_called_once()

        # с подключением — через host.run_remote("automation-run")
        host.connected = True
        dlg._run_rule(rule.id)
        self.assertEqual(len(host._calls), 1)
        call = host._calls[0]
        self.assertEqual(call["name"], "automation-run")
        self.assertTrue(call["auto_reconnect"])
        self.assertEqual(dlg._running, rule.id)
        self.assertFalse(dlg._rows[rule.id]["btn_run"].isEnabled())
        self.assertEqual(dlg._rows[rule.id]["btn_run"].text(), "Выполняется…")

        ssh = RecordingSSH([CommandResult("cmd", "hi", "", 0)])
        result = call["fn"](ssh, None)
        self.assertEqual(ssh.calls, ["echo hi"])
        call["on_ok"](result)
        self.assertIsNone(dlg._running)
        self.assertIn("выполнено", dlg.status_label.text())
        self.assertTrue(dlg._rows[rule.id]["btn_run"].isEnabled())
        self.assertEqual(dlg._rows[rule.id]["btn_run"].text(), "Выполнить")

        # ненулевой код возврата
        dlg._run_rule(rule.id)
        call2 = host._calls[-1]
        result2 = call2["fn"](RecordingSSH([CommandResult("cmd", "", "fail", 3)]), None)
        call2["on_ok"](result2)
        self.assertIsNone(dlg._running)
        self.assertIn("ошибка", dlg.status_label.text().lower())
        self.assertIn("fail", dlg.status_label.text())

        # ошибка SSH
        dlg._run_rule(rule.id)
        call3 = host._calls[-1]
        call3["on_err"]("ssh down")
        self.assertIsNone(dlg._running)
        self.assertIn("ssh down", dlg.status_label.text())
        self.assertIn("ошибка", dlg.status_label.text().lower())

    def test_refresh_button_reloads_store(self) -> None:
        _td, store = self._temp_store()
        host = self._host()
        dlg = self._dialog(host, store)
        self.assertEqual(dlg._rows, {})
        store.add_rule(
            AutomationRule(
                name="Внешнее правило",
                trigger="on_disconnect",
                action="sleep_deck",
            )
        )
        dlg.btn_refresh.click()
        self.assertEqual(len(dlg._rows), 1)


if __name__ == "__main__":
    unittest.main()
