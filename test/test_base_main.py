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
             "_load_language_statics", "_normalize_for_matching", "_text_has_exit_intention", "_initialize_buttons", "_instantiate_input_stream",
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
        self.assertIn("self._run_loop_active = True", source)
        self.assertIn("while not self._exit_requested and self._is_pitxu_active:", source)
        self.assertNotIn("while True:", source[source.index("self._run_loop_active = True"):][:600])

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
        holder._dictate = types.SimpleNamespace(close=step("speech to text"))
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
        self.assertEqual(calls, ["scheduler", "chatbot busy", "microphone unmute", "vad flag", "buttons", "persist state", "emoji stats",
                                 "idle mode off",
                                 # The displays are cleared and their processes done with it before the processes finish.
                                 "displays cleared", "wait queues", "wait processes",
                                 "speech to text", "processes and queues",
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
