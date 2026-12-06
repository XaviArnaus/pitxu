"""The threads and processes that must not die: an error in one action, pass or block is logged and the next one runs (no hardware)."""
import os
import queue
import sys
import traceback
import types
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from support import *  # noqa: F401,F403

XPROCESS = "pitxu/lib/abstract/xprocess.py"
MONITOR = "pitxu/lib/core/shared_memory_monitor.py"
CAPTURE = "pitxu/lib/speech_to_text/capture_handler.py"
METER = "pitxu/lib/text_to_speech/speaker_level_meter.py"


class Log:
    def __init__(self): self.errors, self.warnings = [], []
    def error(self, message): self.errors.append(message)
    def warning(self, message): self.warnings.append(message)
    def debug(self, message): pass
    def info(self, message): pass


# ---------------------------------------------------------------- Xprocess.run

class Parent:
    def run(self): pass


class XprocessBase(Parent):
    pass


INITIALIZE, FINISH, DO, SAY = "INITIALIZE", "FINISH", "DO", "SAY"


def make_process(items, failing=(), finish_fails=False):
    holder = methods_of(XPROCESS, ["run", "_handle_item", "mark_input_queue_task_as_done", "ensure_nice_string"], {
        "Xprocess": XprocessBase, "signal": types.SimpleNamespace(signal=lambda *a: None, SIGTERM=15, SIG_IGN=1),
        "XprocAction": types.SimpleNamespace(INITIALIZE=INITIALIZE, FINISH=FINISH, DO=DO), "full_stack": lambda: "the stack"})
    process = type("Process", (holder, XprocessBase), {})()
    feed = iter(list(items) + [None])
    process._queue = types.SimpleNamespace(get=lambda: next(feed), task_done=lambda: process.events.append("task_done"))
    process._PROCESS_NAME, process._xlog, process._log_debug = "TEST", Log(), lambda m: None
    process._xconfig, process.events, process._current_action = None, [], None
    process._initialize_on_every_run = lambda: None
    process.set_busy = lambda: process.events.append("busy")
    process.unset_busy = lambda: process.events.append("idle")

    def run_with_context(config, log, action, param):
        process.events.append(("did", action))
        if action in failing:
            raise ValueError(f"{action} failed")
    process.run_with_context = run_with_context
    process.do = lambda *a: process.events.append("do")
    process.initialize = lambda: process.events.append("initialize")

    def finish():
        process.events.append("finish")
        if finish_fails:
            raise RuntimeError("finish failed")
    process.finish = finish
    return process


class XprocessTests(unittest.TestCase):

    def test_an_action_that_fails_is_logged_and_the_next_one_runs(self):
        process = make_process([("BAD", None), (SAY, "hi")], failing=("BAD",))
        process.run()
        self.assertIn(("did", SAY), process.events)
        self.assertIn("BAD", process._xlog.errors[0])
        self.assertIn("ValueError", process._xlog.errors[0])
        self.assertEqual(process._xlog.errors[1], "the stack")

    def test_the_busy_flag_is_always_released_and_the_task_marked_done(self):
        process = make_process([("BAD", None)], failing=("BAD",))
        process.run()
        self.assertEqual(process.events, ["busy", ("did", "BAD"), "task_done", "idle"])

    def test_the_busy_flag_goes_up_and_down_for_every_action(self):
        process = make_process([(SAY, 1), (SAY, 2)])
        process.run()
        self.assertEqual(process.events.count("busy"), 2)
        self.assertEqual(process.events.count("idle"), 2)

    def test_the_initialization_is_not_busy_even_if_it_fails(self):
        process = make_process([(INITIALIZE, None), (SAY, 1)])
        process.initialize = lambda: (_ for _ in ()).throw(RuntimeError("model"))
        process.run()
        self.assertEqual(process.events.count("busy"), 1)
        self.assertIn(("did", SAY), process.events)

    def test_finish_ends_the_loop_even_if_it_fails(self):
        process = make_process([(FINISH, None), (SAY, "never")], finish_fails=True)
        process.run()
        self.assertNotIn(("did", SAY), process.events)
        self.assertEqual(process.events[-1], "idle")

    def test_a_broken_queue_still_ends_the_process_quietly(self):
        process = make_process([])
        process._queue.get = lambda: (_ for _ in ()).throw(EOFError("pipe"))
        process.run()
        self.assertIn("EOFError", process._xlog.errors[0])


# ------------------------------------------------------- SharedMemoryMonitor

def make_monitor(passes, flag_callbacks=()):
    """ A monitor whose pass is the given function (called with the number of the pass), and that stops after `len(passes)` of them. """
    clock, sleeps = [0], []
    holder = methods_of(MONITOR, ["_shared_memory_control_loop", "trigger_callback_for_shared_memory_flag", "get_shared_memory_flag_name_for"],
                        {"time": types.SimpleNamespace(sleep=sleeps.append), "traceback": traceback})
    monitor = holder()
    monitor.FAILURE_BACKOFF_SECONDS, monitor.FAILURE_MAX_BACKOFF_SECONDS = 0.2, 5.0
    monitor.is_active, monitor._stats, monitor.sleeps = True, {"passes": 0}, sleeps
    monitor._xlog = Log()
    monitor.shared_memory = types.SimpleNamespace(_map_index_to_flag={1: "network_busy"})
    monitor._shared_memory_flag_to_callback = list(flag_callbacks)
    monitor.calls = []

    def one_pass():
        number = clock[0]
        clock[0] += 1
        if clock[0] >= len(passes):
            monitor.is_active = False        # the last pass is the last
        passes[number](monitor)

    monitor._check_shared_memory_flags = one_pass
    monitor._check_shared_memory_values = lambda: None
    monitor._wait_for_next_pass = lambda: None
    return monitor


def ok(monitor): monitor.calls.append("ok")
def boom(monitor): raise OSError("the list is unreadable")


class MonitorTests(unittest.TestCase):

    def test_a_pass_that_fails_is_logged_and_the_monitor_goes_on(self):
        monitor = make_monitor([ok, boom, ok, ok])
        monitor._shared_memory_control_loop()
        self.assertEqual(monitor.calls, ["ok", "ok", "ok"])
        self.assertIn("OSError", monitor._xlog.errors[0])
        self.assertIn("Traceback", monitor._xlog.errors[1])

    def test_failures_in_a_row_wait_longer_up_to_a_limit(self):
        monitor = make_monitor([boom] * 40 + [ok])
        monitor._shared_memory_control_loop()
        self.assertEqual(monitor.sleeps[:3], [0.2, 0.4, 0.6000000000000001])
        self.assertEqual(max(monitor.sleeps), 5.0)

    def test_a_long_streak_does_not_flood_the_log(self):
        monitor = make_monitor([boom] * 120 + [ok])
        monitor._shared_memory_control_loop()
        self.assertLess(len(monitor._xlog.errors), 20)

    def test_a_failure_while_it_is_being_closed_is_the_end_and_not_an_error(self):
        def closing(monitor):
            monitor.is_active = False
            raise ValueError("the shared memory is gone")
        monitor = make_monitor([closing])
        monitor._shared_memory_control_loop()
        self.assertEqual(monitor._xlog.errors, [])

    def test_a_callback_that_fails_does_not_stop_the_others_of_the_flag(self):
        monitor = make_monitor([ok], flag_callbacks=[
            ("bad", 1, True, lambda: (_ for _ in ()).throw(KeyError("x")), False),
            ("good", 1, True, lambda: monitor.calls.append("good"), False)])
        monitor.trigger_callback_for_shared_memory_flag("bad", 1, True)
        monitor.trigger_callback_for_shared_memory_flag("good", 1, True)
        self.assertEqual(monitor.calls, ["good"])
        self.assertIn("bad", monitor._xlog.errors[0])
        self.assertIn("NETWORK_BUSY", monitor._xlog.errors[0])


# ------------------------------------------------------------- CaptureHandler

def make_capture(chunks, failing_chunks=()):
    holder = methods_of(CAPTURE, ["_process_raw_chunks_worker"], {"Queue": queue, "full_stack": lambda: "the stack"})
    handler = holder()
    handler.internal_queue = queue.Queue()
    for chunk in chunks:
        handler.internal_queue.put(chunk)
    handler.is_active, handler.queue, handler.processed = True, object(), []
    handler._xlog = Log()
    handler.should_skip_audio_input = lambda: False

    def process(chunk):
        handler.processed.append(chunk)
        if chunk in failing_chunks:
            raise ValueError("bad block")
        if len(handler.processed) == len(chunks):
            handler.is_active = False
    handler._process_raw_chunk = process
    return handler


class CaptureTests(unittest.TestCase):

    def test_a_block_that_fails_is_logged_and_skipped_and_the_worker_goes_on(self):
        handler = make_capture([b"a", b"b", b"c"], failing_chunks=(b"b",))
        handler._process_raw_chunks_worker()
        self.assertEqual(handler.processed, [b"a", b"b", b"c"])
        self.assertIn("ValueError", handler._xlog.errors[0])

    def test_the_skipped_blocks_are_not_processed(self):
        handler = make_capture([b"a"])
        handler.should_skip_audio_input = lambda: True
        handler.is_active = True
        handler.internal_queue.put(None)
        # The only block is dropped, and the worker only leaves when it is closed: do it from the outside, like Main does.
        import threading
        threading.Timer(0.8, lambda: setattr(handler, "is_active", False)).start()
        handler._process_raw_chunks_worker()
        self.assertEqual(handler.processed, [])


# ----------------------------------------------------------- SpeakerLevelMeter

try:
    import numpy
except ImportError:  # pragma: no cover
    numpy = None


@unittest.skipIf(numpy is None, "numpy is not installed here")
class MeterTests(unittest.TestCase):

    def meter(self, publish):
        import importlib.util
        spec = importlib.util.spec_from_file_location("speaker_level_meter", os.path.join(REPO, METER))
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        self.logged = []
        return module.SpeakerLevelMeter(publish=publish, log=self.logged.append)

    def test_a_publish_that_fails_never_reaches_the_speech_and_is_said_once(self):
        def publish(level): raise OSError("the list")
        meter = self.meter(publish)
        meter.stop()
        meter.stop()
        self.assertEqual(len(self.logged), 1)
        self.assertIn("OSError", self.logged[0])

    def test_a_publish_that_works_again_says_the_next_failure(self):
        results = [OSError("a"), None, OSError("b")]
        def publish(level):
            result = results.pop(0)
            if result: raise result
        meter = self.meter(publish)
        meter.stop(); meter.stop(); meter.stop()
        self.assertEqual(len(self.logged), 2)

    def test_audio_that_cannot_be_measured_does_not_break_the_speech(self):
        meter = self.meter(lambda level: None)
        meter.feed(None, 22050)
        self.assertEqual(len(self.logged), 1)
        self.assertIn("measure", self.logged[0])

    def test_good_audio_is_still_scheduled(self):
        meter = self.meter(lambda level: None)
        meter.feed(numpy.zeros(22050, dtype="int16"), 22050)
        self.assertFalse([message for message in self.logged if "could not" in message])     # (the tuning log of the chunk is not a failure)
        self.assertGreater(len(meter._schedule), 0)
        meter.close()


if __name__ == "__main__":
    unittest.main()
