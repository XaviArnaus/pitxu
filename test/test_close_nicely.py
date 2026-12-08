"""
The closing of the application: what is released, in which order, and that a failing step never stops the next ones.

These tests describe how `close_nicely()` behaves, so it can move (to the parent class that Main and the Client share)
without changing. They work with the methods taken from the source, and fakes for everything that is closed.
"""
import os
import sys
import tempfile
import types
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from support import *  # noqa: F401,F403

# Where the closing lives: the parent class (the frame and what every application releases) and Main (what only it has).
FILES = MAIN_FILES
METHODS = ["close_nicely", "_safe_step", "_before_closing_resources", "_closing_steps", "_common_closing_steps", "_release_status_led", "_led_input"]

# What close_nicely() does, in order, when every resource exists (the name is what the fakes below record).
FULL_ORDER = [
    "scheduler",
    "summary",
    "chatbot busy",
    "microphone unmute",
    "vad flag",
    "remote turns",
    "buttons",
    "device monitor",
    "input stream",
    "persist state",
    "emoji stats",
    "reminders",
    "lists",
    "idle mode off",
    "clear device",
    "chatbot session manager",
    "server",
    "capture handler",
    "speech to text",
    "processes and queues",
    "support",
    # The block that always runs.
    "shared memory monitor",
    "shared memory",
    "interaction",
    "doorbell",
]
ALWAYS_RUNS = ["shared memory monitor", "shared memory", "interaction", "doorbell"]


class Log:
    def __init__(self): self.lines = []
    def info(self, message): self.lines.append(message)
    warning = error = debug = info


class FakeStopwatch:
    def continue_or_start(self, name): return name
    def stop(self, started): return "0.1"
    def stop_and_report(self): return "report"


def build(calls, fail=None, execution_mode="local", **only):
    """
    A holder with the methods of the closing and a fake for every resource. `fail` is {step name: exception} to raise in
    that step. `only` sets a resource to None (`server=None`).
    """
    fail = fail or {}

    def step(name):
        def run(*args, **kwargs):
            calls.append(name)
            if name in fail:
                raise fail[name]
        return run

    class FakeAsyncio:
        @staticmethod
        def get_event_loop(): return None

        @staticmethod
        def run_coroutine_threadsafe(coroutine, loop): step("chatbot session manager")()

    holder_class = methods_of(FILES, METHODS, {
        "EmojiStats": types.SimpleNamespace(flush=step("emoji stats")),
        "DoorbellWaiter": types.SimpleNamespace(close=step("doorbell")),
        "SystemReader": types.SimpleNamespace(process_rss=lambda scale=1: 1, MEGABYTES=1),
        "asyncio": FakeAsyncio,
        "sys": sys,
        "full_stack": lambda: "",
    })
    holder = holder_class()
    holder.CLOSING_SEQUENCE = class_constant("pitxu/lib/core/base_main.py", "CLOSING_SEQUENCE")
    holder.CLOSING_FAILED_EXIT_CODE = class_constant("pitxu/lib/core/base_main.py", "CLOSING_FAILED_EXIT_CODE")
    holder._closing_failed = False

    memory_manager = types.SimpleNamespace(close=step("shared memory"))
    holder._interaction = types.SimpleNamespace(
        unset_chatbot_busy=step("chatbot busy"), unmute_microphone=step("microphone unmute"),
        unset_vad_detected=step("vad flag"), set_idle_mode_off=step("idle mode off"), clear_device=step("clear device"),
        get_process_pool=lambda: types.SimpleNamespace(get_memory_manager=lambda: memory_manager),
        close=step("interaction"))
    resources = {
        "_scheduler": types.SimpleNamespace(shutdown=step("scheduler")),
        "_remote_turns": types.SimpleNamespace(close=step("remote turns")),
        "_buttons": types.SimpleNamespace(close=step("buttons")),
        "_device_monitor": types.SimpleNamespace(close=step("device monitor")),
        "_input_stream": types.SimpleNamespace(close=step("input stream")),
        "_reminders": types.SimpleNamespace(close=step("reminders")),
        "_lists": types.SimpleNamespace(close=step("lists")),
        "_chatbot_session_manager": object(),
        "_server": types.SimpleNamespace(close=step("server")),
        "_capture_handler": types.SimpleNamespace(close=step("capture handler")),
        "_dictate": types.SimpleNamespace(close=step("speech to text")),
        "_support": types.SimpleNamespace(close=step("support")),
        "_shared_memory_monitor": types.SimpleNamespace(close=step("shared memory monitor")),
        # Main has no LED (the Client does: see test_base_main).
        "_status_led": None,
    }
    for name, resource in resources.items():
        setattr(holder, name, resource)
    for name, value in only.items():
        setattr(holder, name, value)

    holder._xlog, holder._log_debug = Log(), lambda message: None
    holder._xparams = Dictionary({"execution_mode": execution_mode})
    holder._xconfig = cfg(tempfile.mkdtemp())
    holder._stopwatch = FakeStopwatch()
    holder._is_pitxu_active, holder._tokens_counter = True, 0
    holder.persist_state = step("persist state")
    holder._summarize_current_conversation = lambda reason, wait=False: step("summary")()
    holder._close_chatbot_session_manager = lambda: None
    holder._finish_processes_and_queues = step("processes and queues")
    return holder


class CloseNicelyTests(unittest.TestCase):

    def close(self, holder, **kwargs):
        with self.assertRaises(SystemExit) as raised:
            holder.close_nicely(**kwargs)
        return raised.exception.code

    def test_everything_is_released_in_this_order_and_the_process_exits(self):
        calls = []
        code = self.close(build(calls))
        self.assertEqual(calls, FULL_ORDER)
        self.assertEqual(code, 0)

    def test_it_is_not_active_anymore_and_a_second_call_does_nothing(self):
        calls = []
        holder = build(calls)
        self.close(holder)
        self.assertFalse(holder._is_pitxu_active)
        calls.clear()
        holder.close_nicely()   # No SystemExit either: it returns at once.
        self.assertEqual(calls, [])

    def test_without_the_final_exit_it_returns(self):
        calls = []
        build(calls).close_nicely(avoid_final_exit=True)
        self.assertEqual(calls, FULL_ORDER)

    def test_what_does_not_exist_is_skipped(self):
        calls = []
        holder = build(calls, _scheduler=None, _remote_turns=None, _buttons=None, _device_monitor=None, _input_stream=None, _reminders=None, _lists=None,
                       _chatbot_session_manager=None, _server=None, _capture_handler=None, _dictate=None, _support=None,
                       _shared_memory_monitor=None)
        self.close(holder)
        skipped = {"scheduler", "remote turns", "buttons", "device monitor", "input stream", "reminders", "lists", "chatbot session manager", "server",
                   "capture handler", "speech to text", "support", "shared memory monitor"}
        self.assertEqual(calls, [name for name in FULL_ORDER if name not in skipped])

    def test_the_summary_is_not_made_in_test_mode_nor_when_the_config_says_so(self):
        calls = []
        self.close(build(calls, execution_mode="test"))
        self.assertNotIn("summary", calls)
        calls = []
        holder = build(calls)
        holder._xconfig = cfg(tempfile.mkdtemp(), **{"memory.summarize_on_close": False})
        self.close(holder)
        self.assertNotIn("summary", calls)

    def test_a_failing_step_never_stops_the_next_ones(self):
        for failing in FULL_ORDER:
            with self.subTest(failing=failing):
                calls = []
                holder = build(calls, fail={failing: RuntimeError("broken pipe")})
                self.close(holder)
                self.assertEqual(calls, FULL_ORDER, f"after the failure of [{failing}]")
                self.assertTrue(any(failing in line or "broken pipe" in line for line in holder._xlog.lines), failing)

    def test_the_last_block_runs_even_if_something_that_is_not_an_exception_escapes(self):
        calls = []
        holder = build(calls, fail={"input stream": KeyboardInterrupt()})
        with self.assertRaises(KeyboardInterrupt):
            holder.close_nicely()
        self.assertEqual(calls[-len(ALWAYS_RUNS):], ALWAYS_RUNS)


if __name__ == "__main__":
    unittest.main()
