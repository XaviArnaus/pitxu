"""
The parent class that Main and the Client share (BaseMain): that what it owns is not copied back into them, and how the
Client closes. Taken from the source, without importing the applications (they need the hardware).
"""
import ast
import os
import sys
import tempfile
import types
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from support import *  # noqa: F401,F403

BASE = "pitxu/lib/core/base_main.py"
CLIENT = "pitxu/main_client.py"
CLIENT_FILES = [CLIENT, BASE]


def defined_in_class(path: str, class_name: str) -> set[str]:
    tree = ast.parse(read_file(os.path.join(REPO, path)))
    for node in tree.body:
        if isinstance(node, ast.ClassDef) and node.name == class_name:
            return {item.name for item in node.body if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef))}
    raise AssertionError(f"{path} has no class {class_name}")


def bases_of(path: str, class_name: str) -> list[str]:
    tree = ast.parse(read_file(os.path.join(REPO, path)))
    for node in tree.body:
        if isinstance(node, ast.ClassDef) and node.name == class_name:
            return [base.id for base in node.bases if isinstance(base, ast.Name)]
    raise AssertionError(f"{path} has no class {class_name}")


class StructureTests(unittest.TestCase):

    # What the parent owns: the applications only add to it (the hooks), they do not have their own copy.
    OWNED = {"__init__", "_handle_signal", "_safe_step", "_finish_processes_and_queues", "close_nicely", "persist_state",
             "_load_language_statics", "_normalize_for_matching", "_text_has_exit_intention", "_initialize_buttons", "_instantiate_input_stream", "_initialize_core",
             "_initialize_schedulers", "_initialize_reactions", "_wait_until_exit",
             "get_seconds_since_last_interaction", "reset_last_interaction_event_mark", "_holding_percentage_for", "_wake_up",
             "_start_listening_phase", "_end_listening_phase", "_go_idle_now", "_show_holding_bar_now",
             "_tick_interaction_countdown", "_finish_interaction_countdown", "_text_continues_ongoing_interaction",
             "_text_initial_words_intend_to_trigger_interaction", "_normalize_name_mishearings", "_text_is_only_trigger_words", "deliver_outcome", "do_every_minute_tasks", "do_every_second_tasks",
             "_common_closing_steps"}

    def test_main_and_the_client_are_children_of_it(self):
        self.assertEqual(bases_of("pitxu/main.py", "Main"), ["BaseMain"])
        self.assertEqual(bases_of(CLIENT, "MainClient"), ["BaseMain"])

    def test_nothing_that_the_parent_owns_is_copied_into_the_applications(self):
        self.assertTrue(self.OWNED <= defined_in_class(BASE, "BaseMain"))
        for path, name in (("pitxu/main.py", "Main"), (CLIENT, "MainClient")):
            self.assertEqual(self.OWNED & defined_in_class(path, name), set(), f"{name} copies what BaseMain owns")

    def test_the_client_closes_through_the_hooks_only(self):
        self.assertEqual({"_closing_steps", "_clear_displays_and_wait"} & defined_in_class(CLIENT, "MainClient"),
                         {"_closing_steps", "_clear_displays_and_wait"})
        self.assertNotIn("close_nicely", defined_in_class(CLIENT, "MainClient"))

    def test_the_run_loop_of_the_client_closes_outside_the_signal_handler(self):
        source = read_file(os.path.join(REPO, CLIENT))
        self.assertIn("await self._wait_until_exit()", source)

    def test_the_parent_stays_light(self):
        # What is heavy or needs the hardware is imported where it is used: the Client runs in a very small device.
        imports = [node for node in ast.parse(read_file(os.path.join(REPO, BASE))).body if isinstance(node, (ast.Import, ast.ImportFrom))
                   and not (isinstance(node, ast.ImportFrom) and node.module == "typing")]
        modules = {node.module if isinstance(node, ast.ImportFrom) else node.names[0].name for node in imports}
        for heavy in ("pitxu.lib.gpio.buttons", "pitxu.lib.utils.maintenance", "pitxu.lib.utils.app_state",
                      "pitxu.lib.interaction.interaction", "pitxu.lib.speech_to_text.capture_handler", "pitxu.lib.speech_to_text.input_stream", "sounddevice", "gpiozero"):
            self.assertNotIn(heavy, modules, heavy)


class InputStreamTests(unittest.TestCase):

    def holder(self, mode, made):
        class Real:
            def __init__(self, config, params): made.append(("real", params.get("audio_parameters"), params.get("capture_handler_callback")))
        class Mocked:
            def __init__(self, config, params): made.append(("mocked",))
        # A stand-in for the module: the real one needs the sound library, that is not in every machine.
        name = "pitxu.lib.speech_to_text.input_stream"
        self._name, self._saved = name, sys.modules.get(name)
        sys.modules[name] = types.SimpleNamespace(InputStream=Real, MockedInputStream=Mocked)
        holder = methods_of(BASE, ["_instantiate_input_stream"], {"Dictionary": Dictionary})()
        holder._xparams, holder._xconfig = Dictionary({"execution_mode": mode}), None
        return holder

    def tearDown(self):
        if hasattr(self, "_name"):
            if self._saved is None:
                sys.modules.pop(self._name, None)
            else:
                sys.modules[self._name] = self._saved

    def test_it_is_created_with_the_parameters_and_the_callback_it_is_given(self):
        made = []
        callback = lambda *a: None
        holder = self.holder("public", made)
        self.assertIs(holder._instantiate_input_stream({"input_samplerate": 16000}, callback), holder._input_stream)
        self.assertEqual(made, [("real", {"input_samplerate": 16000}, callback)])

    def test_in_test_mode_it_captures_nothing(self):
        made = []
        self.holder("test", made)._instantiate_input_stream({}, None)
        self.assertEqual(made, [("mocked",)])


class CoreInitTests(unittest.TestCase):
    """ The core, the reactions and the wait for the end that every application shares. """

    NAMES = ["_initialize_core", "_flags_to_control", "_after_core_initialized", "_initialize_reactions", "_reactions_params",
             "_wait_until_exit", "_wire_status_led"]

    def holder(self, **namespace):
        holder = methods_of(BASE, self.NAMES, {"Dictionary": Dictionary, "asyncio": FakeAsyncioSleep, **namespace})()
        holder._xconfig, holder._xparams = None, Dictionary({"language": "en", "app_version": "1", "execution_mode": "public"})
        holder._xlog = types.SimpleNamespace(info=lambda m: None, debug=lambda m: None)
        holder._is_pitxu_active = True
        holder._status_led = None
        return holder

    def stand_ins(self, calls):
        """ The classes that the core creates are imported when it runs: stand-ins for them. """
        def maker(name):
            class Made:
                def __init__(self, config=None, params=None):
                    calls.append((name, params))
                def initialize_new_shared_memory_flags(self): calls.append(("flags",))
                def initialize_new_shared_memory_values(self): calls.append(("values",))
                def mute_microphone(self): calls.append(("mute",))
            return Made
        modules = {
            "pitxu.lib.core.shared_memory_manager": types.SimpleNamespace(SharedMemoryManager=maker("memory")),
            "pitxu.lib.core.shared_memory_monitor": types.SimpleNamespace(SharedMemoryMonitor=maker("monitor")),
            "pitxu.lib.core.xprocess_pool": types.SimpleNamespace(XprocessPool=maker("pool")),
            "pitxu.lib.interaction.interaction": types.SimpleNamespace(Interaction=maker("interaction")),
            "pitxu.lib.interaction.reactions": types.SimpleNamespace(Reactions=maker("reactions")),
        }
        saved = {name: sys.modules.get(name) for name in modules}
        sys.modules.update(modules)
        self.addCleanup(lambda: [sys.modules.pop(n) if m is None else sys.modules.__setitem__(n, m) for n, m in saved.items()])

    def test_the_core_is_created_in_order_and_ends_with_the_microphone_muted(self):
        calls = []
        self.stand_ins(calls)
        holder = self.holder()
        holder._state = "state"
        holder._after_core_initialized = lambda: calls.append(("hook",))
        from pitxu.lib.microservice.microservice_base import MicroserviceBase
        self.addCleanup(MicroserviceBase.set_connection_health, None)
        holder._initialize_core()
        self.assertEqual([c[0] for c in calls], ["memory", "flags", "values", "pool", "interaction", "monitor", "hook", "mute"])
        # The failed calls to Main are counted by the whole process, with this application's state.
        self.assertIs(MicroserviceBase._connection_health, holder._connection_health)
        self.assertEqual(holder._connection_health._state, "state")
        pool_params = [c[1] for c in calls if c[0] == "pool"][0]
        self.assertEqual(pool_params.get("language"), "en")
        self.assertIs(holder._interaction.__class__.__name__, "Made")

    def test_the_common_flags_are_the_idle_ones_and_the_voice_detection_in_this_order(self):
        flags = self.holder()._flags_to_control()
        self.assertEqual([flag[0] for flag in flags], ["idle mode ON", "idle mode OFF", "vad detected ON"])
        # The "out of idle" one depends on the first time the flag is seen.
        self.assertEqual([flag[4] for flag in flags], [False, True, False])

    def test_main_puts_its_flag_in_front_of_the_common_ones(self):
        self.assertIn("_flags_to_control", defined_in_class("pitxu/main.py", "Main"))
        self.assertIn("_after_core_initialized", defined_in_class("pitxu/main.py", "Main"))

    def test_the_reactions_get_the_common_params_and_what_the_application_adds(self):
        calls = []
        self.stand_ins(calls)
        holder = self.holder()
        holder._interaction, holder._state, holder._chatbot_client_callbacks = "interaction", "state", {"tool": 1}
        holder.close_nicely = lambda: None
        holder._reactions_params = lambda: {"remember_conversation_callback": "remember"}
        holder._initialize_reactions(input_stream="stream")
        params = [c[1] for c in calls if c[0] == "reactions"][0]
        for key, value in {"interaction": "interaction", "state": "state", "input_stream": "stream", "language": "en",
                           "remember_conversation_callback": "remember"}.items():
            self.assertEqual(params.get(key), value, key)
        self.assertEqual(params.get("client_callbacks"), {"tool": 1})

    def test_the_wait_does_not_hold_the_test_mode(self):
        holder = self.holder()
        holder._xparams = Dictionary({"execution_mode": "test"})
        FakeAsyncioSleep.run(holder._wait_until_exit())

    def test_the_wait_closes_when_a_signal_asked_and_touches_nothing_after_it(self):
        # Closing releases the shared memory: reading the idle flag afterwards raised a TypeError.
        calls = []
        holder = self.holder()
        holder._exit_requested, holder._run_loop_active = True, False
        holder.close_nicely = lambda: calls.append("close")
        holder._interaction = types.SimpleNamespace(
            set_idle_mode_off=lambda: calls.append("idle off"),
            wait_for_foreground_display_queue_to_empty=lambda: calls.append("queue"),
            wait_for_busy_foreground_display_to_idle=lambda: calls.append("idle"))
        FakeAsyncioSleep.run(holder._wait_until_exit())
        self.assertTrue(holder._run_loop_active)
        self.assertEqual(calls, ["close"])

    def test_when_the_closing_exits_the_process_nothing_is_touched_after_it(self):
        # close_nicely() ends with sys.exit(0): everything is released already, shared memory included.
        calls = []
        holder = self.holder()
        holder._exit_requested = True

        def closing():
            holder._is_pitxu_active = False
            raise SystemExit(0)
        holder.close_nicely = closing
        holder._interaction = types.SimpleNamespace(
            set_idle_mode_off=lambda: calls.append("idle off"), wait_for_foreground_display_queue_to_empty=lambda: calls.append("queue"),
            wait_for_busy_foreground_display_to_idle=lambda: calls.append("idle"))
        FakeAsyncioSleep.run(holder._wait_until_exit())
        self.assertEqual(calls, [])

    def test_it_still_leaves_the_state_when_it_was_not_closed_yet(self):
        calls = []
        holder = self.holder()
        holder._exit_requested = True

        def closing(): raise SystemExit(0)
        holder.close_nicely = closing
        holder._interaction = types.SimpleNamespace(
            set_idle_mode_off=lambda: calls.append("idle off"), wait_for_foreground_display_queue_to_empty=lambda: None,
            wait_for_busy_foreground_display_to_idle=lambda: None)
        FakeAsyncioSleep.run(holder._wait_until_exit())
        self.assertEqual(calls, ["idle off"])


class FakeAsyncioSleep:
    @staticmethod
    async def sleep(seconds): pass

    @staticmethod
    def run(coroutine):
        import asyncio
        loop = asyncio.new_event_loop()
        try:
            return loop.run_until_complete(coroutine)
        finally:
            loop.close()


class FakeAsyncio:
    @staticmethod
    def get_event_loop(): return None
    @staticmethod
    def run_coroutine_threadsafe(coroutine, loop): pass


class LedWiringTests(unittest.TestCase):
    """ The status LED in the application: created only if the config says so, fed by the shared memory, never a reason to fail. """

    NAMES = ["_initialize_status_led", "_led_input", "_wire_status_led"]

    class Config:
        def __init__(self, enabled): self.enabled = enabled
        def get(self, key, default=None): return self.enabled if key == "gpio.leds.enabled" else default

    class Log:
        def __init__(self): self.warnings = []
        def warning(self, m): self.warnings.append(m)

    def holder(self, enabled=True, led_class=None):
        calls = []

        class Led:
            def __init__(self, config=None, params=None): calls.append(("created",))
            def set_input(self, name, active): calls.append(("input", name, active))

        stand_in = types.SimpleNamespace(StatusLed=led_class or Led)
        saved = sys.modules.get("pitxu.lib.gpio.status_led")
        sys.modules["pitxu.lib.gpio.status_led"] = stand_in
        self.addCleanup(lambda: sys.modules.__setitem__("pitxu.lib.gpio.status_led", saved) if saved else sys.modules.pop("pitxu.lib.gpio.status_led", None))
        holder = methods_of(BASE, self.NAMES, {})()
        holder._xconfig, holder._xparams, holder._xlog = self.Config(enabled), None, self.Log()
        holder._status_led, holder._shared_memory_monitor = None, None
        holder.calls = calls
        return holder

    def test_nothing_is_created_if_the_config_does_not_enable_it(self):
        holder = self.holder(enabled=False)
        self.assertIsNone(holder._initialize_status_led())
        self.assertIsNone(holder._status_led)
        holder._led_input("chatbot", True)         # no LED: nothing happens
        self.assertEqual(holder.calls, [])

    def test_it_starts_as_starting(self):
        holder = self.holder()
        holder._initialize_status_led()
        self.assertEqual(holder.calls, [("created",), ("input", "starting", True)])

    def test_a_led_that_fails_to_start_leaves_the_application_without_it(self):
        class Broken:
            def __init__(self, config=None, params=None): raise RuntimeError("no GPIO")
        holder = self.holder(led_class=Broken)
        self.assertIsNone(holder._initialize_status_led())
        self.assertIsNone(holder._status_led)
        self.assertEqual(len(holder._xlog.warnings), 1)

    def test_a_led_that_fails_later_is_never_an_error_of_the_caller(self):
        holder = self.holder()
        holder._status_led = types.SimpleNamespace(set_input=lambda name, active: (_ for _ in ()).throw(RuntimeError("busy")))
        holder._led_input("chatbot", True)
        self.assertEqual(len(holder._xlog.warnings), 1)

    def monitor(self, failures=0):
        registered = {"flags": [], "values": []}
        monitor = types.SimpleNamespace(
            set_callback_for_shared_memory_flag=lambda name, flag, activation, callback: registered["flags"].append((name, flag, activation, callback)),
            set_callback_for_shared_memory_value=lambda name, value, callback: registered["values"].append((name, value, callback)),
            shared_memory=types.SimpleNamespace(read_shared_memory_value=lambda index: failures))
        return monitor, registered

    def test_it_listens_to_the_flags_in_both_directions(self):
        from definitions import SHARED_CHATBOT_BUSY, SHARED_DSI_LCD_IDLE_MODE, SHARED_NETWORK_BUSY
        holder = self.holder()
        holder._initialize_status_led()
        holder._shared_memory_monitor, registered = self.monitor()
        holder._wire_status_led()
        self.assertEqual([(flag, activation) for _, flag, activation, _ in registered["flags"]],
                         [(SHARED_CHATBOT_BUSY, True), (SHARED_CHATBOT_BUSY, False), (SHARED_NETWORK_BUSY, True),
                          (SHARED_NETWORK_BUSY, False), (SHARED_DSI_LCD_IDLE_MODE, True), (SHARED_DSI_LCD_IDLE_MODE, False)])
        holder.calls.clear()
        for name, flag, activation, callback in registered["flags"]:
            callback()
        self.assertEqual(holder.calls, [("input", "chatbot", True), ("input", "chatbot", False), ("input", "network", True),
                                        ("input", "network", False), ("input", "idle", True), ("input", "idle", False)])

    def test_the_failed_calls_are_the_connection_input(self):
        from definitions import SHARED_CONNECTION_FAILURES
        for failures, expected in ((0, False), (3, True), (None, False)):
            holder = self.holder()
            holder._initialize_status_led()
            holder._shared_memory_monitor, registered = self.monitor(failures)
            holder._wire_status_led()
            self.assertEqual(registered["values"][0][1], SHARED_CONNECTION_FAILURES)
            holder.calls.clear()
            registered["values"][0][2]()
            self.assertEqual(holder.calls, [("input", "connection", expected)], failures)

    def test_a_new_error_event_in_any_process_is_an_error_of_the_led(self):
        from definitions import SHARED_LAST_ERROR_AT
        holder = self.holder()
        holder._initialize_status_led()
        reported = []
        holder._status_led.report_error = lambda *args: reported.append(args)
        stamps = [0.0, 0.0, 1000.5, 1001.0]
        monitor, registered = self.monitor()
        monitor.shared_memory = types.SimpleNamespace(read_shared_memory_value=lambda index: stamps.pop(0))
        holder._shared_memory_monitor = monitor
        holder._wire_status_led()
        name, index, callback = [v for v in registered["values"] if v[1] == SHARED_LAST_ERROR_AT][0]
        callback()          # the first time it is seen: what was there before (0 in a new memory), not an error
        self.assertEqual(reported, [])
        callback()          # it changed to 0 again: nothing
        self.assertEqual(reported, [])
        callback()          # a new stamp
        self.assertEqual(len(reported), 1)
        callback()          # another one
        self.assertEqual(len(reported), 2)

    def test_nothing_is_wired_without_a_led_or_without_a_monitor(self):
        holder = self.holder(enabled=False)
        holder._shared_memory_monitor, registered = self.monitor()
        holder._wire_status_led()
        self.assertEqual(registered, {"flags": [], "values": []})
        holder = self.holder()
        holder._initialize_status_led()
        holder._wire_status_led()          # no monitor yet


class ClientClosingTests(unittest.TestCase):

    def holder(self, calls, **only):
        def step(name):
            def run(*args, **kwargs): calls.append(name)
            return run

        holder_class = methods_of(CLIENT_FILES, ["close_nicely", "_safe_step", "_before_closing_resources", "_closing_steps",
                                                 "_common_closing_steps", "_clear_displays_and_wait", "clear_displays", "_release_status_led", "_led_input"], {
            "EmojiStats": types.SimpleNamespace(flush=step("emoji stats")),
            "DoorbellWaiter": types.SimpleNamespace(close=step("doorbell")),
            "SystemReader": types.SimpleNamespace(process_rss=lambda scale=1: 1, MEGABYTES=1),
            "sys": sys, "full_stack": lambda: "", "asyncio": FakeAsyncio,
        })
        holder = holder_class()
        holder.CLOSING_SEQUENCE = class_constant(BASE, "CLOSING_SEQUENCE")
        holder.CLOSING_FAILED_EXIT_CODE = class_constant(BASE, "CLOSING_FAILED_EXIT_CODE")
        holder._closing_failed = False
        memory_manager = types.SimpleNamespace(close=step("shared memory"))
        holder._interaction = types.SimpleNamespace(
            unset_chatbot_busy=step("chatbot busy"), unmute_microphone=step("microphone unmute"),
            unset_vad_detected=step("vad flag"), set_idle_mode_off=step("idle mode off"), clear_device=step("clear device"),
            displays_are_combined=lambda: True, clear_combined_display=step("displays cleared"),
            wait_for_all_queues_to_empty=step("wait queues"), wait_for_all_busy_processes_to_idle=step("wait processes"),
            get_process_pool=lambda: types.SimpleNamespace(
                get_memory_manager=lambda: memory_manager,
                list_of_processes=lambda: [], finish_processes_and_queues=step("processes and queues")),
            close=step("interaction"))
        holder._scheduler = types.SimpleNamespace(shutdown=step("scheduler"))
        holder._turn = types.SimpleNamespace(close=step("client turn"))
        holder._listener = None           # push to talk: there is no listener to stop
        holder._status_led = types.SimpleNamespace(close=step("status led"), set_input=lambda name, active: calls.append(("led", name, active)))
        holder._restart_cancelled = types.SimpleNamespace(set=step("restart wait cancelled"))
        for name, value in only.items():
            setattr(holder, name, value)
        holder._xlog, holder._log_debug = types.SimpleNamespace(info=lambda m: None, warning=lambda m: None, error=lambda m: None,
                                                                debug=lambda m: None), lambda m: None
        holder._xparams, holder._xconfig = Dictionary({"execution_mode": "client"}), cfg(tempfile.mkdtemp())
        holder._stopwatch = types.SimpleNamespace(continue_or_start=lambda name: name, stop=lambda s: "0", stop_and_report=lambda: "")
        holder._is_pitxu_active, holder._tokens_counter = True, 0
        holder.persist_state = step("persist state")
        holder._finish_processes_and_queues = step("processes and queues")
        holder._shared_memory_monitor = None
        holder._buttons = types.SimpleNamespace(close=step("buttons"))
        holder._input_stream = None
        return holder

    def test_the_client_closes_what_it_has_in_the_order_of_the_parent(self):
        calls = []
        with self.assertRaises(SystemExit):
            self.holder(calls).close_nicely()
        self.assertEqual(calls, [
                                 # The LED says "closing" before anything else, and goes on saying it until the end.
                                 ("led", "closing", True),
                                 "scheduler",
                                 # A wait for Main to restart is given up, and a turn in course is given back to Main
                                 #   before anything it needs is closed.
                                 "restart wait cancelled", "client turn",
                                 "chatbot busy", "microphone unmute", "vad flag", "buttons", "persist state", "emoji stats",
                                 "idle mode off",
                                 # The displays are cleared and their processes done with it before the processes finish.
                                 "displays cleared", "wait queues", "wait processes",
                                 "processes and queues",
                                 "shared memory", "interaction", "doorbell",
                                 # The LED is the last thing: it is left off (systemd paints what comes next).
                                 "status led"])

    def test_a_step_that_fails_while_closing_makes_the_led_red_and_the_exit_code_2(self):
        calls = []
        holder = self.holder(calls)
        def broken(): raise RuntimeError("stuck pipe")
        holder._input_stream = types.SimpleNamespace(close=broken)
        holder._buttons = types.SimpleNamespace(close=broken)
        with self.assertRaises(SystemExit) as raised:
            holder.close_nicely()
        self.assertEqual(raised.exception.code, 2)
        self.assertIn(("led", "closing_failed", True), calls)
        # Everything else was released, and the LED was not turned off: it stays red until the process ends.
        self.assertIn("doorbell", calls)
        self.assertNotIn("status led", calls)

    def test_a_failure_while_the_application_is_active_is_not_a_failed_closing(self):
        calls = []
        holder = self.holder(calls)
        def broken(): raise RuntimeError("night task")
        self.assertIsNone(holder._safe_step("night task", broken))
        self.assertFalse(holder._closing_failed)
        self.assertNotIn(("led", "closing_failed", True), calls)

    def test_a_closing_that_went_well_exits_with_0_and_leaves_the_led_off(self):
        calls = []
        with self.assertRaises(SystemExit) as raised:
            self.holder(calls).close_nicely()
        self.assertEqual(raised.exception.code, 0)
        self.assertNotIn(("led", "closing_failed", True), calls)

    def test_without_the_final_exit_a_failed_closing_still_leaves_the_led_red(self):
        calls = []
        holder = self.holder(calls)
        holder._buttons = types.SimpleNamespace(close=lambda: (_ for _ in ()).throw(RuntimeError("x")))
        holder.close_nicely(avoid_final_exit=True)
        self.assertNotIn("status led", calls)

    def test_the_client_does_not_summarize_the_shared_conversation_when_it_closes(self):
        calls = []
        holder = self.holder(calls)
        holder._summarize_current_conversation = lambda *a, **k: calls.append("summary")
        with self.assertRaises(SystemExit):
            holder.close_nicely()
        self.assertNotIn("summary", calls)


if __name__ == "__main__":
    unittest.main()
