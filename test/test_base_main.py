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
             "_wait_until_exit"]

    def holder(self, **namespace):
        holder = methods_of(BASE, self.NAMES, {"Dictionary": Dictionary, "asyncio": FakeAsyncioSleep, **namespace})()
        holder._xconfig, holder._xparams = None, Dictionary({"language": "en", "app_version": "1", "execution_mode": "public"})
        holder._xlog = types.SimpleNamespace(info=lambda m: None, debug=lambda m: None)
        holder._is_pitxu_active = True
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


class ClientClosingTests(unittest.TestCase):

    def holder(self, calls, **only):
        def step(name):
            def run(*args, **kwargs): calls.append(name)
            return run

        holder_class = methods_of(CLIENT_FILES, ["close_nicely", "_safe_step", "_before_closing_resources", "_closing_steps",
                                                 "_common_closing_steps", "_clear_displays_and_wait", "clear_displays"], {
            "EmojiStats": types.SimpleNamespace(flush=step("emoji stats")),
            "DoorbellWaiter": types.SimpleNamespace(close=step("doorbell")),
            "SystemReader": types.SimpleNamespace(process_rss=lambda scale=1: 1, MEGABYTES=1),
            "sys": sys, "full_stack": lambda: "", "asyncio": FakeAsyncio,
        })
        holder = holder_class()
        holder.CLOSING_SEQUENCE = class_constant(BASE, "CLOSING_SEQUENCE")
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
        self.assertEqual(calls, ["scheduler",
                                 # A wait for Main to restart is given up, and a turn in course is given back to Main
                                 #   before anything it needs is closed.
                                 "restart wait cancelled", "client turn",
                                 "chatbot busy", "microphone unmute", "vad flag", "buttons", "persist state", "emoji stats",
                                 "idle mode off",
                                 # The displays are cleared and their processes done with it before the processes finish.
                                 "displays cleared", "wait queues", "wait processes",
                                 "processes and queues",
                                 "shared memory", "interaction", "doorbell"])

    def test_the_client_does_not_summarize_the_shared_conversation_when_it_closes(self):
        calls = []
        holder = self.holder(calls)
        holder._summarize_current_conversation = lambda *a, **k: calls.append("summary")
        with self.assertRaises(SystemExit):
            holder.close_nicely()
        self.assertNotIn("summary", calls)


if __name__ == "__main__":
    unittest.main()
