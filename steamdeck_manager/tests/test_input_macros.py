"""Unit-тесты макросов геймпада: core.input_macros (модель, хранилище, run_macro) и MacrosDialog."""

from __future__ import annotations

import json
import os
import tempfile
import threading
import types
import unittest
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from steamdeck_manager.core.input_macros import (
    MAX_DELAY_MS,
    MAX_DURATION_MS,
    MAX_STEPS,
    STEP_ACTIONS,
    Macro,
    MacroError,
    MacroStep,
    MacroStore,
    default_macros_path,
    deserialize_macro,
    make_step,
    macro_from_dict,
    macro_to_dict,
    record_step,
    run_macro,
    serialize_macro,
    step_from_dict,
    step_to_dict,
    validate_macro,
    validate_step,
)
from steamdeck_manager.core.remote_input import GAMEPAD_BUTTONS
from steamdeck_manager.tests.fakes import RecordingSSH


def _macro(macro_id: str = "m1", name: str = "Макрос", steps=None, created_at: float = 0.0, **kwargs) -> Macro:
    if "id" in kwargs:
        macro_id = kwargs.pop("id")
    if kwargs:
        raise TypeError(f"unexpected arguments: {sorted(kwargs)}")
    if steps is None:
        steps = [MacroStep("A", "tap", 100, 50)]
    return validate_macro(Macro(id=macro_id, name=name, steps=list(steps), created_at=created_at))


class FakeGamepadInput:
    """Повторяет API RemoteInput: ``gamepad_button(name, pressed)``."""

    def __init__(self) -> None:
        self.events: list[tuple] = []

    def gamepad_button(self, name: str, pressed: bool) -> None:
        self.events.append(("gamepad_button", name, bool(pressed)))


class FakePressReleaseInput:
    """Объект ввода только с ``press(button)`` / ``release(button)``."""

    def __init__(self) -> None:
        self.events: list[tuple] = []

    def press(self, button: str) -> None:
        self.events.append(("press", button))

    def release(self, button: str) -> None:
        self.events.append(("release", button))


class FakeTapInput(FakePressReleaseInput):
    """Объект ввода с собственным ``tap(button, hold_ms=...)``."""

    def tap(self, button: str, hold_ms: int = 0) -> None:
        self.events.append(("tap", button, hold_ms))


class SleepRecorder:
    def __init__(self) -> None:
        self.calls: list[float] = []

    def __call__(self, seconds: float) -> None:
        self.calls.append(seconds)


class MacroModelTests(unittest.TestCase):
    def test_step_validation_and_make_step(self) -> None:
        step = validate_step(MacroStep(" a ", " TAP ", 100, 50))
        self.assertEqual(step, MacroStep("A", "tap", 100, 50))
        self.assertEqual(make_step("dpad_up", "press", 0, 0), MacroStep("DPAD_UP", "press", 0, 0))
        self.assertEqual(make_step("x", "release", MAX_DURATION_MS, MAX_DELAY_MS).delay_ms, 60000)
        self.assertEqual(set(STEP_ACTIONS), {"tap", "press", "release"})
        # все кнопки из GAMEPAD_BUTTONS допустимы
        for button in GAMEPAD_BUTTONS:
            self.assertEqual(make_step(button).button, button)

        bad_steps = [
            MacroStep("Z", "tap", 100, 50),
            MacroStep("", "tap", 100, 50),
            MacroStep("A", "hold", 100, 50),
            MacroStep("A", "", 100, 50),
            MacroStep("A", "tap", -1, 50),
            MacroStep("A", "tap", MAX_DURATION_MS + 1, 50),
            MacroStep("A", "tap", 1.5, 50),
            MacroStep("A", "tap", True, 50),
            MacroStep("A", "tap", "100", 50),
            MacroStep("A", "tap", 100, -1),
            MacroStep("A", "tap", 100, MAX_DELAY_MS + 1),
            MacroStep("A", "tap", 100, 2.5),
            MacroStep("A", "tap", 100, False),
            MacroStep(None, "tap", 100, 50),  # type: ignore[arg-type]
            MacroStep("A", None, 100, 50),  # type: ignore[arg-type]
        ]
        for step in bad_steps:
            with self.subTest(step=step):
                with self.assertRaises(MacroError):
                    validate_step(step)
        with self.assertRaises(MacroError):
            validate_step("A")

    def test_macro_validation(self) -> None:
        macro = validate_macro(Macro(id=" m1 ", name="  Комбо  ", steps=[MacroStep("a", "tap", 100, 50)], created_at=10))
        self.assertEqual(macro.id, "m1")
        self.assertEqual(macro.name, "Комбо")
        self.assertEqual(macro.steps, [MacroStep("A", "tap", 100, 50)])
        self.assertEqual(macro.created_at, 10.0)
        # created_at как числовая строка / 0 по умолчанию
        self.assertEqual(validate_macro(Macro(name="M", steps=[MacroStep()], created_at="12.5")).created_at, 12.5)
        self.assertEqual(validate_macro(Macro(name="M", steps=[MacroStep()], created_at=None)).created_at, 0.0)

        bad_macros = [
            "not a macro",
            Macro(name="   ", steps=[MacroStep()]),
            Macro(name="x" * 101, steps=[MacroStep()]),
            Macro(name="M", steps=[]),
            Macro(name="M", steps="not a list"),
            Macro(name="M", steps=[MacroStep("A", "tap", 100, 50), MacroStep("Z", "tap", 100, 50)]),
            Macro(name="M", steps=[MacroStep()] * (MAX_STEPS + 1)),
            Macro(name="M", steps=[MacroStep()], created_at=-1),
            Macro(name="M", steps=[MacroStep()], created_at=True),
            Macro(name="M", steps=[MacroStep()], created_at=float("nan")),
            Macro(name=5, steps=[MacroStep()]),  # type: ignore[arg-type]
        ]
        for item in bad_macros:
            with self.subTest(item=item):
                with self.assertRaises(MacroError):
                    validate_macro(item)
        with self.assertRaises(MacroError) as ctx:
            validate_macro(Macro(name="M", steps=[MacroStep("A"), MacroStep("Z")]))
        self.assertIn("Шаг 2", str(ctx.exception))

    def test_record_step(self) -> None:
        macro = Macro(name="Запись")
        added = record_step(macro, "b", "tap", 150, 25)
        self.assertEqual(added, MacroStep("B", "tap", 150, 25))
        self.assertEqual(macro.steps, [added])
        record_step(macro, "DPAD_LEFT", "press", 0, 10)
        self.assertEqual([s.button for s in macro.steps], ["B", "DPAD_LEFT"])

        plain: list[MacroStep] = []
        added2 = record_step(plain, "x", "release")
        self.assertEqual(added2, MacroStep("X", "release", 100, 50))
        self.assertEqual(plain, [added2])

        # ошибка не добавляет шаг
        with self.assertRaises(MacroError):
            record_step(macro, "Z", "tap")
        with self.assertRaises(MacroError):
            record_step(macro, "A", "hold")
        self.assertEqual(len(macro.steps), 2)
        with self.assertRaises(MacroError):
            record_step("not a target", "A")  # type: ignore[arg-type]
        # лимит шагов
        full = Macro(name="Full", steps=[MacroStep()] * MAX_STEPS)
        with self.assertRaises(MacroError):
            record_step(full, "A")

    def test_serialization_roundtrip(self) -> None:
        macro = _macro(
            id="m1",
            name="Комбо",
            steps=[
                MacroStep("A", "tap", 100, 50),
                MacroStep("DPAD_DOWN", "press", 0, 20),
                MacroStep("DPAD_DOWN", "release", 0, 0),
            ],
            created_at=1700000000.0,
        )
        data = macro_to_dict(macro)
        self.assertEqual(data["id"], "m1")
        self.assertEqual(data["steps"][0], {"button": "A", "action": "tap", "duration_ms": 100, "delay_ms": 50})
        self.assertEqual(macro_from_dict(json.loads(json.dumps(data, ensure_ascii=False))), macro)
        self.assertEqual(Macro.from_dict(data), macro)
        self.assertEqual(macro.to_dict(), data)
        self.assertEqual(step_from_dict(data["steps"][1]), MacroStep("DPAD_DOWN", "press", 0, 20))
        self.assertEqual(step_to_dict(MacroStep("a", "tap")), {"button": "A", "action": "tap", "duration_ms": 100, "delay_ms": 50})

        text = serialize_macro(macro)
        self.assertIsInstance(text, str)
        self.assertIn("Комбо", text)  # ensure_ascii=False
        self.assertEqual(deserialize_macro(text), macro)
        self.assertEqual(deserialize_macro(text.encode("utf-8")), macro)

        for bad in ("{broken", "[]", json.dumps({"name": "M", "steps": "nope"}),
                    json.dumps({"name": "M", "steps": []}),
                    json.dumps({"name": "M", "steps": [{"button": "Z"}]})):
            with self.subTest(bad=bad):
                with self.assertRaises(MacroError):
                    deserialize_macro(bad)
        with self.assertRaises(MacroError):
            deserialize_macro(123)  # type: ignore[arg-type]
        with self.assertRaises(MacroError):
            macro_from_dict([])
        with self.assertRaises(MacroError):
            step_from_dict([])
        # значения по умолчанию для отсутствующих полей шага
        self.assertEqual(step_from_dict({"button": "A"}), MacroStep("A", "tap", 100, 50))


class MacroStoreTests(unittest.TestCase):
    def test_crud_and_persistence(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, "nested", "input_macros.json")
            store = MacroStore(path)
            self.assertEqual(store.list_macros(), [])
            self.assertIsNone(store.get_macro("missing"))

            m1 = store.add_macro(
                Macro(name="  Подтвердить  ", steps=[MacroStep("A", "tap", 100, 50)])
            )
            self.assertTrue(m1.id)
            self.assertEqual(m1.name, "Подтвердить")
            self.assertGreater(m1.created_at, 0)
            self.assertEqual(m1.steps, [MacroStep("A", "tap", 100, 50)])

            m2 = store.add_macro(
                Macro(
                    id="second",
                    name="Вниз",
                    steps=[MacroStep("DPAD_DOWN", "press", 0, 20), MacroStep("DPAD_DOWN", "release", 0, 0)],
                    created_at=1234.0,
                )
            )
            self.assertEqual(m2.id, "second")
            self.assertEqual(m2.created_at, 1234.0)
            self.assertEqual([m.id for m in store.list_macros()], [m1.id, "second"])
            self.assertEqual(store.get_macro("second").steps[1].action, "release")

            # дубликат id при добавлении запрещён
            with self.assertRaises(MacroError):
                store.add_macro(Macro(id="second", name="Дубль", steps=[MacroStep()]))

            # обновление (upsert): id и created_at сохраняются
            updated = store.save_macro(
                Macro(
                    id="second",
                    name="Вниз (изм.)",
                    steps=[MacroStep("DPAD_DOWN", "tap", 80, 10)],
                    created_at=0.0,
                )
            )
            self.assertEqual(updated.name, "Вниз (изм.)")
            self.assertEqual(updated.created_at, 1234.0)
            self.assertEqual(store.get_macro("second").steps, [MacroStep("DPAD_DOWN", "tap", 80, 10)])
            self.assertEqual(len(store.list_macros()), 2)

            # новый макрос без id
            auto = store.save_macro(Macro(name="Авто", steps=[MacroStep("B", "press", 0, 0)]))
            self.assertTrue(auto.id)
            self.assertGreater(auto.created_at, 0)
            self.assertEqual(len(store.list_macros()), 3)

            # невалидный макрос не сохраняется
            with self.assertRaises(MacroError):
                store.save_macro(Macro(name="Пусто", steps=[]))
            with self.assertRaises(MacroError):
                store.add_macro(Macro(name="Плохо", steps=[MacroStep("Z")]))

            # файл: версия, число записей, нет временных файлов, копии изолированы
            with open(path, "r", encoding="utf-8") as fh:
                raw = json.load(fh)
            self.assertEqual(raw["version"], MacroStore.FORMAT_VERSION)
            self.assertEqual(len(raw["macros"]), 3)
            self.assertEqual([f for f in os.listdir(os.path.dirname(path)) if f.endswith(".tmp")], [])
            listed = store.list_macros()
            listed[0].name = "Изменено в памяти"
            self.assertNotEqual(store.get_macro(m1.id).name, "Изменено в памяти")

            # новый экземпляр читает с диска
            store2 = MacroStore(path)
            self.assertEqual([m.id for m in store2.list_macros()], [m1.id, "second", auto.id])
            self.assertEqual(store2.get_macro("second").name, "Вниз (изм.)")
            self.assertEqual(store2.get_macro("second").created_at, 1234.0)

            # удаление
            self.assertTrue(store2.delete_macro(m1.id))
            self.assertFalse(store2.delete_macro(m1.id))
            self.assertIsNone(store2.get_macro(m1.id))
            self.assertEqual([m.id for m in store2.list_macros()], ["second", auto.id])

    def test_corrupt_and_invalid_records(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, "input_macros.json")
            store = MacroStore(path)
            with open(path, "w", encoding="utf-8") as fh:
                fh.write("{broken")
            self.assertEqual(store.list_macros(), [])
            with open(path, "w", encoding="utf-8") as fh:
                json.dump({"version": 1, "macros": "nope"}, fh)
            self.assertEqual(store.list_macros(), [])

            good = macro_to_dict(_macro(id="ok", name="Хороший"))
            payload = {
                "version": 1,
                "macros": [
                    good,
                    "junk",
                    {"id": "no-steps", "name": "Пусто", "steps": []},
                    {"id": "bad-step", "name": "Плохо", "steps": [{"button": "Z", "action": "tap"}]},
                    {"id": "ok", "name": "Дубль", "steps": [{"button": "A", "action": "tap"}]},
                    {"name": "Без id", "steps": [{"button": "A", "action": "tap"}]},
                ],
            }
            with open(path, "w", encoding="utf-8") as fh:
                json.dump(payload, fh, ensure_ascii=False)
            macros = store.list_macros()
            self.assertEqual([m.id for m in macros], ["ok"])
            self.assertEqual(macros[0].name, "Хороший")

            # старый формат — просто список макросов
            with open(path, "w", encoding="utf-8") as fh:
                json.dump([good], fh, ensure_ascii=False)
            self.assertEqual([m.id for m in store.list_macros()], ["ok"])

    def test_default_path(self) -> None:
        with mock.patch.dict(os.environ, {"APPDATA": r"C:\FakeAppData"}):
            path = default_macros_path()
        self.assertEqual(path, os.path.join(r"C:\FakeAppData", "SteamDeckManager", "input_macros.json"))


class RunMacroTests(unittest.TestCase):
    def test_remote_input_gamepad_button_api(self) -> None:
        macro = _macro(
            steps=[
                MacroStep("A", "tap", 100, 50),
                MacroStep("B", "press", 0, 20),
                MacroStep("B", "release", 0, 0),
            ]
        )
        inp = FakeGamepadInput()
        sleep = SleepRecorder()
        executed = run_macro(macro, inp, sleep=sleep)
        self.assertEqual(executed, 3)
        self.assertEqual(
            inp.events,
            [
                ("gamepad_button", "A", True),
                ("gamepad_button", "A", False),
                ("gamepad_button", "B", True),
                ("gamepad_button", "B", False),
            ],
        )
        self.assertEqual(sleep.calls, [0.1, 0.05, 0.02])

    def test_press_release_input(self) -> None:
        macro = _macro(
            steps=[
                MacroStep("X", "tap", 200, 0),
                MacroStep("Y", "press", 0, 10),
                MacroStep("Y", "release", 0, 0),
            ]
        )
        inp = FakePressReleaseInput()
        sleep = SleepRecorder()
        self.assertEqual(run_macro(macro, inp, sleep=sleep), 3)
        self.assertEqual(
            inp.events,
            [("press", "X"), ("release", "X"), ("press", "Y"), ("release", "Y")],
        )
        self.assertEqual(sleep.calls, [0.2, 0.01])

    def test_tap_method_is_used_when_available(self) -> None:
        macro = _macro(
            steps=[MacroStep("A", "tap", 300, 40), MacroStep("B", "press", 0, 0), MacroStep("B", "release", 0, 0)]
        )
        inp = FakeTapInput()
        sleep = SleepRecorder()
        self.assertEqual(run_macro(macro, inp, sleep=sleep), 3)
        self.assertEqual(inp.events, [("tap", "A", 300), ("press", "B"), ("release", "B")])
        # длительность тапа обрабатывает сам tap(); sleep вызывается только для паузы
        self.assertEqual(sleep.calls, [0.04])

    def test_zero_durations_do_not_call_sleep(self) -> None:
        macro = _macro(steps=[MacroStep("A", "tap", 0, 0)])
        inp = FakeGamepadInput()
        sleep = SleepRecorder()
        self.assertEqual(run_macro(macro, inp, sleep=sleep), 1)
        self.assertEqual(inp.events, [("gamepad_button", "A", True), ("gamepad_button", "A", False)])
        self.assertEqual(sleep.calls, [])

    def test_leftover_pressed_buttons_are_released(self) -> None:
        # одиночный press без release — кнопка отпускается в конце
        inp = FakeGamepadInput()
        macro = _macro(steps=[MacroStep("A", "press", 0, 0)])
        self.assertEqual(run_macro(macro, inp, sleep=SleepRecorder()), 1)
        self.assertEqual(
            inp.events,
            [("gamepad_button", "A", True), ("gamepad_button", "A", False)],
        )

        # несколько нажатых — отпускаются в обратном порядке
        inp2 = FakeGamepadInput()
        macro2 = _macro(steps=[MacroStep("A", "press", 0, 0), MacroStep("B", "press", 0, 0)])
        run_macro(macro2, inp2, sleep=SleepRecorder())
        self.assertEqual(
            inp2.events,
            [
                ("gamepad_button", "A", True),
                ("gamepad_button", "B", True),
                ("gamepad_button", "B", False),
                ("gamepad_button", "A", False),
            ],
        )

        # явный press + release не даёт лишнего release
        inp3 = FakeGamepadInput()
        macro3 = _macro(steps=[MacroStep("A", "press", 0, 0), MacroStep("A", "release", 0, 0)])
        run_macro(macro3, inp3, sleep=SleepRecorder())
        self.assertEqual(
            inp3.events,
            [("gamepad_button", "A", True), ("gamepad_button", "A", False)],
        )

        # press + tap той же кнопки: после tap кнопка уже отслеживается как нажатая и будет отпущена
        inp4 = FakeGamepadInput()
        macro4 = _macro(
            steps=[MacroStep("A", "press", 0, 0), MacroStep("A", "tap", 10, 0), MacroStep("A", "release", 0, 0)]
        )
        run_macro(macro4, inp4, sleep=SleepRecorder())
        self.assertEqual(
            inp4.events,
            [
                ("gamepad_button", "A", True),
                ("gamepad_button", "A", True),
                ("gamepad_button", "A", False),
                ("gamepad_button", "A", False),
            ],
        )

    def test_error_releases_pressed_buttons_and_propagates(self) -> None:
        class FailingInput(FakeGamepadInput):
            def gamepad_button(self, name: str, pressed: bool) -> None:
                self.events.append(("gamepad_button", name, bool(pressed)))
                if name == "B" and pressed:
                    raise RuntimeError("uinput broken")

        inp = FailingInput()
        macro = _macro(steps=[MacroStep("A", "press", 0, 0), MacroStep("B", "tap", 100, 0)])
        with self.assertRaises(RuntimeError):
            run_macro(macro, inp, sleep=SleepRecorder())
        # A была нажата до ошибки — отпущена в finally
        self.assertEqual(inp.events[0], ("gamepad_button", "A", True))
        self.assertEqual(inp.events[-1], ("gamepad_button", "A", False))
        self.assertIn(("gamepad_button", "B", True), inp.events)

        # ошибка sleep во время tap: кнопка B и ранее нажатая A отпускаются
        inp2 = FakeGamepadInput()

        def bad_sleep(seconds: float) -> None:
            raise RuntimeError("sleep failed")

        macro2 = _macro(steps=[MacroStep("A", "press", 0, 0), MacroStep("B", "tap", 100, 0)])
        with self.assertRaises(RuntimeError):
            run_macro(macro2, inp2, sleep=bad_sleep)
        self.assertEqual(
            inp2.events,
            [
                ("gamepad_button", "A", True),
                ("gamepad_button", "B", True),
                ("gamepad_button", "B", False),
                ("gamepad_button", "A", False),
            ],
        )

    def test_stop_event(self) -> None:
        macro = _macro(steps=[MacroStep("A", "tap", 0, 10), MacroStep("B", "press", 0, 0)])

        # установлен заранее — не выполняется ни один шаг
        inp = FakeGamepadInput()
        stop = threading.Event()
        stop.set()
        self.assertEqual(run_macro(macro, inp, sleep=SleepRecorder(), stop_event=stop), 0)
        self.assertEqual(inp.events, [])
        self.assertEqual(inp.events, [])  # и никаких отпусканий

        # остановка во время паузы после первого шага
        inp2 = FakeGamepadInput()
        stop2 = threading.Event()
        sleep_calls: list[float] = []

        def sleep_and_stop(seconds: float) -> None:
            sleep_calls.append(seconds)
            stop2.set()

        self.assertEqual(run_macro(macro, inp2, sleep=sleep_and_stop, stop_event=stop2), 1)
        self.assertEqual(inp2.events, [("gamepad_button", "A", True), ("gamepad_button", "A", False)])
        self.assertEqual(sleep_calls, [0.01])

    def test_invalid_macro_or_input(self) -> None:
        inp = FakeGamepadInput()
        with self.assertRaises(MacroError):
            run_macro(Macro(name="", steps=[MacroStep()]), inp)
        with self.assertRaises(MacroError):
            run_macro(_macro(steps=[MacroStep("Z")]), inp)
        self.assertEqual(inp.events, [])
        with self.assertRaises(MacroError):
            run_macro(_macro(), None)
        with self.assertRaises(MacroError):
            run_macro(_macro(), object())  # объект без методов ввода
        with self.assertRaises(MacroError):
            run_macro(_macro(), inp, sleep="not callable")  # type: ignore[arg-type]
        self.assertEqual(inp.events, [])

    def test_all_gamepad_buttons_play(self) -> None:
        steps: list[MacroStep] = []
        for button in GAMEPAD_BUTTONS:
            steps.append(MacroStep(button, "press", 0, 0))
            steps.append(MacroStep(button, "release", 0, 0))
        macro = _macro(steps=steps)
        inp = FakeGamepadInput()
        self.assertEqual(run_macro(macro, inp, sleep=SleepRecorder()), len(steps))
        self.assertEqual(len(inp.events), 2 * len(GAMEPAD_BUTTONS))
        self.assertEqual(inp.events[0], ("gamepad_button", "A", True))


class PlayMacroRemoteTests(unittest.TestCase):
    def test_play_macro_remote_starts_runs_and_stops(self) -> None:
        from steamdeck_manager.gui import macros_dialog as md

        instances: list = []

        class FakeRemoteInput:
            def __init__(self, ssh) -> None:
                self.ssh = ssh
                self.calls: list = []
                instances.append(self)

            def gamepad_start(self) -> None:
                self.calls.append("start")

            def gamepad_stop(self) -> None:
                self.calls.append("stop")

            def gamepad_button(self, name: str, pressed: bool) -> None:
                self.calls.append(("button", name, bool(pressed)))

        macro = _macro(steps=[MacroStep("A", "tap", 10, 0), MacroStep("B", "press", 0, 0)])
        sleep = SleepRecorder()
        ssh_obj = RecordingSSH()
        with mock.patch.object(md, "RemoteInput", FakeRemoteInput):
            count = md.play_macro_remote(ssh_obj, macro, sleep=sleep)
        self.assertEqual(count, 2)
        self.assertEqual(len(instances), 1)
        inst = instances[0]
        self.assertIs(inst.ssh, ssh_obj)
        self.assertEqual(inst.calls[0], "start")
        self.assertEqual(inst.calls[-1], "stop")
        self.assertIn(("button", "A", True), inst.calls)
        self.assertIn(("button", "A", False), inst.calls)
        self.assertIn(("button", "B", True), inst.calls)
        # B осталась нажатой — отпущена при завершении, затем stop
        self.assertEqual(inst.calls[-2], ("button", "B", False))
        self.assertEqual(sleep.calls, [0.01])

    def test_play_macro_remote_stops_on_error(self) -> None:
        from steamdeck_manager.gui import macros_dialog as md

        instances: list = []

        class FailingInput:
            fail_on_start = False

            def __init__(self, ssh) -> None:
                self.calls: list = []
                instances.append(self)

            def gamepad_start(self) -> None:
                self.calls.append("start")
                if self.fail_on_start:
                    raise RuntimeError("Виртуальный геймпад недоступен")

            def gamepad_stop(self) -> None:
                self.calls.append("stop")

            def gamepad_button(self, name: str, pressed: bool) -> None:
                self.calls.append(("button", name, bool(pressed)))
                if name == "B" and pressed:
                    raise RuntimeError("send failed")

        with mock.patch.object(md, "RemoteInput", FailingInput):
            with self.assertRaises(RuntimeError):
                md.play_macro_remote(
                    RecordingSSH(),
                    _macro(steps=[MacroStep("A", "press", 0, 0), MacroStep("B", "tap", 10, 0)]),
                    sleep=SleepRecorder(),
                )
            self.assertEqual(instances[-1].calls[0], "start")
            self.assertEqual(instances[-1].calls[-1], "stop")
            self.assertIn(("button", "A", False), instances[-1].calls)

            # если не запустился хелпер — stop не вызывается
            FailingInput.fail_on_start = True
            with self.assertRaises(RuntimeError):
                md.play_macro_remote(RecordingSSH(), _macro(), sleep=SleepRecorder())
            self.assertEqual(instances[-1].calls, ["start"])


class MacrosDialogTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        try:
            from PySide6.QtWidgets import QApplication
        except Exception as exc:  # pragma: no cover
            raise unittest.SkipTest(f"PySide6 недоступен: {exc}")
        cls.app = QApplication.instance() or QApplication(["deckdeck-macros-test"])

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

    def _temp_store(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        return MacroStore(os.path.join(td.name, "input_macros.json"))

    def _dialog(self, host, store, play_fn=None):
        from steamdeck_manager.gui.macros_dialog import MacrosDialog

        dlg = MacrosDialog(None, host, store=store, play_fn=play_fn)
        self.addCleanup(dlg.deleteLater)
        self.addCleanup(dlg.close)
        return dlg

    def test_lists_macros_locally(self) -> None:
        store = self._temp_store()
        host = self._host()
        dlg = self._dialog(host, store)
        self.assertEqual(dlg._rows, {})
        self.assertIn("Макросов: 0", dlg.status_label.text())

        macro = store.add_macro(
            Macro(
                name="Подтвердить диалог",
                steps=[
                    MacroStep("A", "tap", 100, 50),
                    MacroStep("DPAD_DOWN", "press", 0, 20),
                    MacroStep("DPAD_DOWN", "release", 0, 0),
                ],
            )
        )
        dlg._reload()
        self.assertIn(macro.id, dlg._rows)
        row = dlg._rows[macro.id]
        preview = row["preview"].text()
        self.assertIn("A (тап 100 мс)", preview)
        self.assertIn("DPAD_DOWN (нажать)", preview)
        self.assertIn("DPAD_DOWN (отпустить)", preview)
        self.assertEqual(row["chip"]._text, "Шагов: 3")
        self.assertTrue(row["btn_play"].isEnabled())
        self.assertEqual(dlg.status_label.text(), "Макросов: 1")
        # локальный список работает без сети
        self.assertEqual(host._calls, [])

    def test_add_macro_flow_and_validation(self) -> None:
        store = self._temp_store()
        host = self._host()
        dlg = self._dialog(host, store)
        self.assertTrue(dlg.editor.isHidden())
        dlg.btn_add.click()
        self.assertFalse(dlg.editor.isHidden())
        self.assertEqual(len(dlg._step_rows), 1)
        first = dlg._step_rows[0]
        self.assertEqual(first["combo_button"].currentData(), "A")
        self.assertEqual(first["combo_action"].currentData(), "tap")
        self.assertEqual(first["spin_duration"].value(), 100)
        self.assertEqual(first["spin_delay"].value(), 50)

        # пустое имя — ошибка, макрос не сохраняется
        dlg.btn_save_macro.click()
        self.assertFalse(dlg.edit_error_label.isHidden())
        self.assertTrue(dlg.edit_error_label.text())
        self.assertEqual(store.list_macros(), [])

        # заполняем имя и первый шаг: DPAD_DOWN / press / 0 / 10
        dlg.edit_name.setText("  Комбо  ")
        first["combo_button"].setCurrentIndex(first["combo_button"].findData("DPAD_DOWN"))
        first["combo_action"].setCurrentIndex(first["combo_action"].findData("press"))
        first["spin_duration"].setValue(0)
        first["spin_delay"].setValue(10)

        # второй шаг
        dlg.btn_add_step.click()
        self.assertEqual(len(dlg._step_rows), 2)
        second = dlg._step_rows[1]
        second["combo_button"].setCurrentIndex(second["combo_button"].findData("B"))
        second["combo_action"].setCurrentIndex(second["combo_action"].findData("tap"))
        second["spin_duration"].setValue(250)
        second["spin_delay"].setValue(30)
        dlg.btn_save_macro.click()

        macros = store.list_macros()
        self.assertEqual(len(macros), 1)
        saved = macros[0]
        self.assertTrue(saved.id)
        self.assertEqual(saved.name, "Комбо")
        self.assertEqual(saved.steps, [MacroStep("DPAD_DOWN", "press", 0, 10), MacroStep("B", "tap", 250, 30)])
        self.assertGreater(saved.created_at, 0)
        self.assertTrue(dlg.editor.isHidden())
        self.assertIn(saved.id, dlg._rows)
        preview = dlg._rows[saved.id]["preview"].text()
        self.assertIn("DPAD_DOWN (нажать) +10 мс", preview)
        self.assertIn("B (тап 250 мс) +30 мс", preview)
        self.assertIn("сохранён", dlg.status_label.text())

        # макрос без шагов не сохраняется
        dlg.btn_add.click()
        dlg.edit_name.setText("Без шагов")
        dlg._clear_step_rows()
        dlg.btn_save_macro.click()
        self.assertFalse(dlg.edit_error_label.isHidden())
        self.assertIn("шаг", dlg.edit_error_label.text().lower())
        self.assertEqual(len(store.list_macros()), 1)

        # невалидная кнопка (если подменить значение в комбобоксе) — ошибка валидации
        row = dlg._add_step_row(MacroStep("A", "tap", 100, 50))
        row["combo_button"].addItem("BAD", "BAD")
        row["combo_button"].setCurrentIndex(row["combo_button"].findData("BAD"))
        dlg.edit_name.setText("Плохая кнопка")
        dlg.btn_save_macro.click()
        self.assertFalse(dlg.edit_error_label.isHidden())
        self.assertIn("BAD", dlg.edit_error_label.text())
        self.assertEqual(len(store.list_macros()), 1)

    def test_edit_macro_and_remove_step(self) -> None:
        store = self._temp_store()
        macro = store.add_macro(
            Macro(
                name="Старое имя",
                steps=[MacroStep("A", "tap", 100, 50), MacroStep("B", "press", 0, 10)],
                created_at=1234.0,
            )
        )
        host = self._host()
        dlg = self._dialog(host, store)
        dlg._start_edit(macro.id)
        self.assertFalse(dlg.editor.isHidden())
        self.assertEqual(dlg.edit_name.text(), "Старое имя")
        self.assertEqual(len(dlg._step_rows), 2)
        first, second = dlg._step_rows
        self.assertEqual(first["combo_button"].currentData(), "A")
        self.assertEqual(first["combo_action"].currentData(), "tap")
        self.assertEqual(first["spin_duration"].value(), 100)
        self.assertEqual(first["spin_delay"].value(), 50)
        self.assertEqual(second["combo_button"].currentData(), "B")
        self.assertEqual(second["combo_action"].currentData(), "press")
        self.assertEqual(second["spin_duration"].value(), 0)
        self.assertEqual(second["spin_delay"].value(), 10)

        dlg.edit_name.setText("Новое имя")
        second["btn_remove"].click()
        self.assertEqual(len(dlg._step_rows), 1)
        dlg.btn_add_step.click()
        new_row = dlg._step_rows[1]
        new_row["combo_button"].setCurrentIndex(new_row["combo_button"].findData("X"))
        new_row["combo_action"].setCurrentIndex(new_row["combo_action"].findData("release"))
        new_row["spin_duration"].setValue(0)
        new_row["spin_delay"].setValue(5)
        dlg.btn_save_macro.click()

        macros = store.list_macros()
        self.assertEqual(len(macros), 1)
        saved = macros[0]
        self.assertEqual(saved.id, macro.id)
        self.assertEqual(saved.name, "Новое имя")
        self.assertEqual(saved.steps, [MacroStep("A", "tap", 100, 50), MacroStep("X", "release", 0, 5)])
        self.assertEqual(saved.created_at, 1234.0)
        self.assertTrue(dlg.editor.isHidden())
        self.assertEqual(dlg._rows[macro.id]["macro"].name, "Новое имя")
        self.assertIn("X (отпустить) +5 мс", dlg._rows[macro.id]["preview"].text())

        # отмена редактирования ничего не меняет
        dlg._start_edit(macro.id)
        dlg.edit_name.setText("Отмена")
        dlg._cancel_editor()
        self.assertTrue(dlg.editor.isHidden())
        self.assertEqual(store.get_macro(macro.id).name, "Новое имя")

    def test_delete_macro(self) -> None:
        store = self._temp_store()
        macro = store.add_macro(Macro(name="Удалить", steps=[MacroStep("A", "tap", 10, 0)]))
        host = self._host()
        dlg = self._dialog(host, store)
        host.confirm.return_value = False
        dlg._delete_macro(macro.id)
        host.confirm.assert_called_once()
        self.assertIsNotNone(store.get_macro(macro.id))
        self.assertIn(macro.id, dlg._rows)

        host.confirm.return_value = True
        dlg._delete_macro(macro.id)
        self.assertIsNone(store.get_macro(macro.id))
        self.assertEqual(dlg._rows, {})
        self.assertIn("удалён", dlg.status_label.text())

    def test_play_macro_via_run_remote_and_callbacks(self) -> None:
        store = self._temp_store()
        macro = store.add_macro(
            Macro(name="Игра", steps=[MacroStep("A", "tap", 10, 0), MacroStep("B", "tap", 10, 0)])
        )
        host = self._host(connected=True)
        seen: list[tuple] = []

        def fake_player(ssh, item):
            seen.append((ssh, item.id))
            return 2

        dlg = self._dialog(host, store, play_fn=fake_player)
        dlg._play_macro(macro.id)
        self.assertEqual(len(host._calls), 1)
        call = host._calls[0]
        self.assertEqual(call["name"], "macro-play")
        self.assertFalse(call["auto_reconnect"])
        self.assertEqual(dlg._busy_id, macro.id)
        row = dlg._rows[macro.id]
        self.assertFalse(row["btn_play"].isEnabled())
        self.assertEqual(row["btn_play"].text(), "Запуск…")
        self.assertFalse(row["btn_edit"].isEnabled())
        self.assertFalse(row["btn_delete"].isEnabled())

        # повторный запуск во время выполнения игнорируется
        dlg._play_macro(macro.id)
        self.assertEqual(len(host._calls), 1)

        # выполнение в рабочем потоке: fn(ssh, ops) → player(ssh, macro)
        ssh_obj = object()
        count = call["fn"](ssh_obj, None)
        self.assertEqual(count, 2)
        self.assertEqual(seen, [(ssh_obj, macro.id)])
        call["on_ok"](count)
        self.assertIsNone(dlg._busy_id)
        self.assertIn("выполнен", dlg.status_label.text())
        self.assertIn("шагов: 2", dlg.status_label.text())
        self.assertTrue(row["btn_play"].isEnabled())
        self.assertEqual(row["btn_play"].text(), "Запустить")
        self.assertTrue(row["btn_edit"].isEnabled())

        # ошибка выполнения
        dlg._play_macro(macro.id)
        call2 = host._calls[-1]
        call2["on_err"]("Виртуальный геймпад недоступен: нет доступа к /dev/uinput")
        self.assertIsNone(dlg._busy_id)
        self.assertIn("Ошибка макроса", dlg.status_label.text())
        self.assertIn("uinput", dlg.status_label.text())
        self.assertTrue(row["btn_play"].isEnabled())
        self.assertEqual(row["btn_play"].text(), "Запустить")

    def test_play_disconnected(self) -> None:
        store = self._temp_store()
        macro = store.add_macro(Macro(name="Игра", steps=[MacroStep("A", "tap", 10, 0)]))
        host = self._host(connected=False)
        dlg = self._dialog(host, store)
        dlg._play_macro(macro.id)
        self.assertEqual(host._calls, [])
        self.assertIsNone(dlg._busy_id)
        self.assertIn("Нет подключения", dlg.status_label.text())
        host.require_connection.assert_called_once()
        self.assertTrue(dlg._rows[macro.id]["btn_play"].isEnabled())

    def test_connection_lost_resets_busy(self) -> None:
        store = self._temp_store()
        macro = store.add_macro(Macro(name="Игра", steps=[MacroStep("A", "tap", 10, 0)]))
        host = self._host(connected=True)
        dlg = self._dialog(host, store, play_fn=lambda ssh, item: 1)
        dlg._play_macro(macro.id)
        self.assertEqual(dlg._busy_id, macro.id)
        self.assertEqual(len(host._calls), 1)
        host.connected = False
        dlg._on_conn_tick()
        self.assertIsNone(dlg._busy_id)
        self.assertIn("потеряно", dlg.status_label.text())
        row = dlg._rows[macro.id]
        self.assertTrue(row["btn_play"].isEnabled())
        self.assertEqual(row["btn_play"].text(), "Запустить")

        # восстановление связи не запускает макрос само
        host.connected = True
        dlg._on_conn_tick()
        self.assertEqual(len(host._calls), 1)
        self.assertIsNone(dlg._busy_id)


if __name__ == "__main__":
    unittest.main()
