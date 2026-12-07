"""A Painter that fails does not die: it recovers and runs again. A speaker level that cannot be read is a closed mouth (no hardware)."""
import os
import sys
import time as real_time
import traceback
import types
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from support import *  # noqa: F401,F403

PAINTER = "pitxu/lib/canvas_v2/painter/painter.py"
VISUALIZER = "pitxu/lib/canvas_v2/visualizer.py"


class Paint:
    def __init__(self, name): self.name = name


class Area:
    def __init__(self, *paints): self.paints = list(paints)


def make_painter(loop, areas=None, flush_fails=False):
    """ A Painter with the real worker and recovery, and a loop that is the given function (called with the event). """
    clock, sleeps = [0.0], []

    def sleep(seconds):
        sleeps.append(seconds)
        clock[0] += seconds

    painter = methods_of(PAINTER, ["_paint_worker", "_recover_from_loop_error", "_report_error_event"], {
        "time": types.SimpleNamespace(monotonic=lambda: clock[0], sleep=sleep), "traceback": traceback})()
    painter.RECOVERY_BACKOFF_SECONDS, painter.RECOVERY_MAX_BACKOFF_SECONDS = 0.2, 5.0
    painter.RECOVERY_DROP_PENDING_AFTER, painter.RECOVERY_HEALTHY_SECONDS = 3, 30.0
    painter.is_active = True
    painter.areas = areas if areas is not None else {}
    painter.intermediate_interactions_queue = ["pending"]
    painter.removed, painter.sleeps, painter.clock, painter.events = [], sleeps, clock, []
    painter._paint_loop = lambda event: loop(painter, event)
    painter._remove_interaction = lambda paint, queue_name: (painter.removed.append(paint.name), painter.areas[queue_name].paints.remove(paint))
    painter._full_clear = lambda: painter.events.append("clear")
    painter.flush_drawing = (lambda *a: (_ for _ in ()).throw(OSError("device"))) if flush_fails else (lambda *a: painter.events.append("flush"))
    painter.resume_paint = lambda: painter.events.append("resume")
    painter._xlog = types.SimpleNamespace(error=lambda m: painter.events.append(("error", m)), warning=lambda m: painter.events.append(("warning", m)),
                                          debug=lambda m: None, info=lambda m: None)
    painter._screen_valid = True
    return painter


class WorkerTests(unittest.TestCase):

    def test_a_loop_that_ends_normally_ends_the_worker(self):
        calls = []
        painter = make_painter(lambda p, event: calls.append(event))
        painter._paint_worker("event")
        self.assertEqual(calls, ["event"])
        self.assertEqual(painter.sleeps, [])

    def test_a_failing_loop_is_logged_recovered_and_run_again(self):
        runs = []

        def loop(painter, event):
            runs.append(1)
            if len(runs) == 1:
                raise ValueError("not enough values to unpack")

        painter = make_painter(loop, areas={"animations": Area(Paint("mouth")), "background": Area()})
        painter._paint_worker("event")
        self.assertEqual(len(runs), 2)
        self.assertEqual(painter.removed, ["mouth"])
        self.assertEqual(painter.events[-3:], ["clear", "flush", "resume"])
        errors = [message for kind, message in (e for e in painter.events if isinstance(e, tuple)) if kind == "error"]
        self.assertIn("ValueError", errors[0])
        self.assertIn("Traceback", errors[1])
        self.assertTrue(painter._screen_valid is False)

    def test_the_pending_paints_are_kept_after_one_failure(self):
        runs = []
        painter = make_painter(lambda p, e: (runs.append(1), 1 / 0)[1] if len(runs) < 1 else None)
        painter._paint_worker("event")
        self.assertEqual(painter.intermediate_interactions_queue, ["pending"])

    def test_failures_in_a_row_wait_longer_and_then_drop_the_pending_paints(self):
        runs = []

        def loop(painter, event):
            runs.append(1)
            if len(runs) <= 3:
                raise RuntimeError("again")

        painter = make_painter(loop)
        painter._paint_worker("event")
        self.assertEqual(painter.sleeps, [0.2, 0.4, 0.6000000000000001])
        self.assertEqual(painter.intermediate_interactions_queue, [])

    def test_the_wait_has_a_limit(self):
        runs = []

        def loop(painter, event):
            runs.append(1)
            if len(runs) <= 40:
                raise RuntimeError("always")

        painter = make_painter(loop)
        painter._paint_worker("event")
        self.assertEqual(max(painter.sleeps), 5.0)

    def test_a_loop_that_ran_well_for_a_while_starts_a_new_streak(self):
        runs = []

        def loop(painter, event):
            runs.append(1)
            painter.clock[0] += 60                     # it worked for a minute...
            if len(runs) <= 2:
                raise RuntimeError("and failed")

        painter = make_painter(loop)
        painter._paint_worker("event")
        self.assertEqual(painter.sleeps, [0.2, 0.2])

    def test_a_device_that_fails_while_recovering_does_not_stop_the_recovery(self):
        runs = []
        painter = make_painter(lambda p, e: (runs.append(1), 1 / 0)[1] if len(runs) < 1 else None, flush_fails=True)
        painter._paint_worker("event")
        self.assertEqual(painter.events[-1], "resume")
        self.assertTrue(any(isinstance(e, tuple) and e[0] == "warning" and "blank the screen" in e[1] for e in painter.events))

    def test_a_painter_that_is_closed_does_not_run_again_after_a_failure(self):
        runs = []

        def loop(painter, event):
            runs.append(1)
            painter.is_active = False
            raise RuntimeError("while closing")

        painter = make_painter(loop)
        painter._paint_worker("event")
        self.assertEqual(len(runs), 1)

    def test_the_thread_runs_the_worker_that_recovers_and_not_the_loop(self):
        source = read_file(os.path.join(REPO, PAINTER))
        self.assertIn("target=self._paint_worker,", source)
        self.assertIn("def _paint_loop(self, event):", source)


class SpeakerLevelTests(unittest.TestCase):

    def provider(self, memory):
        visualizer = methods_of(VISUALIZER, ["_speaker_level_provider"], {
            "SHARED_SPEAKER_LEVEL": 12, "time": real_time})()
        visualizer.painter = types.SimpleNamespace(get_painter_shared_memory=lambda: types.SimpleNamespace(get_shared_memory_manager=lambda: memory))
        visualizer.warnings = []
        visualizer._xlog = types.SimpleNamespace(warning=visualizer.warnings.append)
        visualizer._log_debug = lambda m: None
        return visualizer._speaker_level_provider(), visualizer


class Memory:
    def __init__(self, reads): self.reads, self.attached, self.reattached = list(reads), 0, 0
    def attach_shared_memory_values_if_needed(self): self.attached += 1
    def reattach_shared_memory_values(self): self.reattached += 1
    def read_shared_memory_value(self, index):
        value = self.reads.pop(0)
        if isinstance(value, Exception):
            raise value
        return value


class SpeakerLevelProviderTests(SpeakerLevelTests):

    def test_the_level_is_quantized_to_the_mouth_frames(self):
        provider, _ = self.provider(Memory([0.0, 0.5, 1.0, 3.0]))
        self.assertEqual([provider() for _ in range(4)], [0, 2, 4, 4])

    def test_an_unreadable_level_is_a_closed_mouth_and_the_list_is_attached_again(self):
        memory = Memory([0.5, ValueError("not enough values to unpack"), 1.0])
        provider, visualizer = self.provider(memory)
        self.assertEqual([provider() for _ in range(3)], [2, 0, 4])
        self.assertEqual(memory.reattached, 1)
        self.assertEqual(len(visualizer.warnings), 1)

    def test_a_streak_of_failures_is_said_once(self):
        memory = Memory([OSError("a"), OSError("b"), OSError("c"), 0.5, OSError("d")])
        provider, visualizer = self.provider(memory)
        [provider() for _ in range(5)]
        self.assertEqual(len(visualizer.warnings), 2)          # the streak, and then the one that came after a good read

    def test_if_attaching_again_fails_it_tries_to_attach_at_the_next_read(self):
        memory = Memory([ValueError("x"), 0.5])
        memory.reattach_shared_memory_values = lambda: (_ for _ in ()).throw(FileNotFoundError("gone"))
        provider, visualizer = self.provider(memory)
        self.assertEqual([provider(), provider()], [0, 2])
        self.assertEqual(memory.attached, 2)


if __name__ == "__main__":
    unittest.main()
