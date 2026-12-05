"""The animation of the countdown (`animations.hold_time`) and the listening one from the press (Visualizer)."""
import logging
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from support import *  # noqa: F401,F403

from pitxu.lib.canvas_v2.painter.painting_command import AnimationsCommand

FILE = "pitxu/lib/canvas_v2/visualizer.py"
NAMES = ["_animation_name", "_listening_animation_name", "_hold_time_animation", "_animation_paint", "_show_hold_time_animation",
         "listening_started", "listening_ended", "_end_waiting_animation", "_end_listening_animation", "_show_error_animation",
         "animation_for_seconds"]


class Paint:
    def __init__(self, name=None, command=None, **kwargs): self.name, self.command, self.kwargs = name, command, kwargs


class Command:
    def __init__(self, command): self.command = command
    def __eq__(self, other): return isinstance(other, Command) and other.command == self.command
    def __hash__(self): return hash(self.command)


class Queue:
    ANIMATIONS = "ANIMATIONS"


class Config:
    def __init__(self, values): self.values = values
    def get(self, key, default=None): return self.values.get(key, default)


class Painter:
    def __init__(self, shown=()):
        self.painted, self.removed = [], []
        self.areas = {Queue.ANIMATIONS: type("Area", (), {"paints": [Paint(name) for name in shown]})()}
        self.free = not shown
        memory = type("M", (), {"read_shared_memory_flag": lambda s, flag: False})()
        self._memory = type("PM", (), {"shared_memory": memory})()
    def is_area_free(self, queue): return self.free
    def get_painter_shared_memory(self): return self._memory
    def paint(self, paint_object): self.painted.append(paint_object)
    def request_removal(self, paint, queue, blank_screen=False): self.removed.append((paint.name, paint.command.command))


class Animations:
    def __init__(self, available): self.available = available
    def get_animation(self, name):
        if name not in self.available:
            raise KeyError(name)
        return type("A", (), {"get_frame_count": lambda s: 4})()


Base = methods_of(FILE, NAMES, {
    "AnimationPaint": Paint, "AnimationsCommand": type("C", (AnimationsCommand,), {}), "PaintObject": lambda paints_by_queue: paints_by_queue,
    "PainterQueue": Queue, "SHARED_NETWORK_BUSY": "n", "SHARED_CHATBOT_BUSY": "c", "SHARED_SPEAKER_BUSY": "s", "SHARED_ANNOUNCEMENT_BUSY": "a"})


class Visualizer(Base):
    LISTENING_PAINT_NAME = "ListeningAnimationPaint"
    WAITING_PAINT_NAME = "WaitingAnimationPaint"
    ERROR_PAINT_NAME = "ErrorAnimationPaint"
    NOTICE_PAINT_NAME = "NoticeAnimationPaint"
    DEFAULT_FOREGROUND_MAINTAIN_SECONDS = 5.0

    def __init__(self, config, shown=(), available=("listening", "eyes")):
        self._xconfig, self._xlog = Config(config), logging.getLogger("t")
        self.painter, self.animations, self.interaction_delays = Painter(shown), Animations(available), {}
        self.macros_animation = type("M", (), {"merge_animation": None})()

    def painted_names(self): return [paint[Queue.ANIMATIONS].name for paint in self.painter.painted]


class HoldTimeTests(unittest.TestCase):

    def test_without_a_key_the_countdown_shows_the_listening_animation_as_always(self):
        visualizer = Visualizer({})
        visualizer._show_hold_time_animation()
        self.assertEqual(visualizer.painted_names(), ["ListeningAnimationPaint"])

    def test_with_its_own_animation_the_countdown_shows_that_one_as_waiting(self):
        visualizer = Visualizer({"animations.hold_time": "eyes"})
        visualizer._show_hold_time_animation()
        paint = visualizer.painter.painted[0][Queue.ANIMATIONS]
        self.assertEqual((paint.name, paint.command.command), ("WaitingAnimationPaint", AnimationsCommand.WAITING))
        self.assertEqual(paint.kwargs["drawing_callback_parameters"], {"animation": "eyes"})

    def test_empty_quotes_mean_no_animation_in_the_countdown(self):
        visualizer = Visualizer({"animations.hold_time": ""})
        visualizer._show_hold_time_animation()
        self.assertEqual(visualizer.painter.painted, [])

    def test_a_name_that_is_not_available_shows_nothing_and_is_said_once(self):
        visualizer = Visualizer({"animations.hold_time": "nope"})
        with self.assertLogs("t", "WARNING") as logs:
            visualizer._show_hold_time_animation()
            visualizer._show_hold_time_animation()
        self.assertEqual((visualizer.painter.painted, len(logs.records)), ([], 1))

    def test_it_waits_for_a_free_area(self):
        visualizer = Visualizer({"animations.hold_time": "eyes"}, shown=("Something",))
        visualizer._show_hold_time_animation()
        self.assertEqual(visualizer.painter.painted, [])


class ListeningTests(unittest.TestCase):

    def test_at_the_press_the_waiting_animation_goes_and_the_listening_one_comes_without_waiting_for_a_free_area(self):
        visualizer = Visualizer({"animations.hold_time": "eyes"}, shown=("WaitingAnimationPaint",))
        visualizer.listening_started()
        self.assertEqual(visualizer.painter.removed, [("WaitingAnimationPaint", AnimationsCommand.WAITING)])
        self.assertEqual(visualizer.painted_names(), ["ListeningAnimationPaint"])

    def test_if_the_countdown_already_shows_the_listening_one_it_does_not_restart(self):
        visualizer = Visualizer({}, shown=("ListeningAnimationPaint",))
        visualizer.listening_started()
        self.assertEqual(visualizer.painted_names(), [])

    def test_without_a_listening_animation_nothing_comes(self):
        visualizer = Visualizer({"animations.listening": ""})
        visualizer.listening_started()
        self.assertEqual(visualizer.painter.painted, [])

    def test_the_end_takes_both_away(self):
        visualizer = Visualizer({})
        visualizer.listening_ended()
        self.assertEqual(sorted(visualizer.painter.removed), sorted([("WaitingAnimationPaint", AnimationsCommand.WAITING),
                                                                      ("ListeningAnimationPaint", AnimationsCommand.LISTENING)]))

    def test_the_dist_documents_the_keys_commented_out_so_main_keeps_its_behaviour(self):
        source = read_file(os.path.join(REPO, "config/animations.yaml.dist"))
        for key in ("hold_time", "error", "connected"):
            self.assertRegex(source, rf"\n  # {key}: \S+")       # an example, commented out
            self.assertNotIn(f"\n  {key}:", source)


class NoticeAnimationTests(unittest.TestCase):

    def test_an_animation_is_shown_for_the_seconds_asked_taking_the_place_of_what_stays(self):
        visualizer = Visualizer({}, shown=("WaitingAnimationPaint",))
        visualizer.animation_for_seconds({"animation": "eyes", "for_seconds": 1.0})
        paint = visualizer.painter.painted[0][Queue.ANIMATIONS]
        self.assertEqual((paint.name, paint.command.command), ("NoticeAnimationPaint", AnimationsCommand.NOTICE))
        self.assertEqual(paint.kwargs["maintain_paint_for_seconds"], 1.0)

    def test_a_name_that_is_missing_or_not_available_shows_nothing(self):
        for animation in (None, "", "nope"):
            visualizer = Visualizer({})
            visualizer.animation_for_seconds({"animation": animation, "for_seconds": 1.0})
            self.assertEqual(visualizer.painter.painted, [], animation)


class ErrorAnimationTests(unittest.TestCase):

    def test_an_error_shows_its_animation_for_as_long_as_the_error(self):
        visualizer = Visualizer({"animations.error": "eyes"})
        visualizer._show_error_animation(3.0)
        paint = visualizer.painter.painted[0][Queue.ANIMATIONS]
        self.assertEqual((paint.name, paint.command.command), ("ErrorAnimationPaint", AnimationsCommand.ERROR))
        self.assertEqual(paint.kwargs["maintain_paint_for_seconds"], 3.0)
        self.assertEqual(paint.kwargs["drawing_callback_parameters"], {"animation": "eyes"})

    def test_it_does_not_wait_for_a_free_area_the_painter_replaces_what_stays(self):
        visualizer = Visualizer({"animations.error": "eyes"}, shown=("ListeningAnimationPaint",))
        visualizer._show_error_animation(3.0)
        self.assertEqual(visualizer.painted_names(), ["ErrorAnimationPaint"])

    def test_without_the_key_or_with_an_animation_that_is_not_there_nothing_is_shown(self):
        for config in ({}, {"animations.error": ""}, {"animations.error": "nope"}):
            visualizer = Visualizer(config)
            visualizer._show_error_animation(3.0)
            self.assertEqual(visualizer.painter.painted, [], config)


if __name__ == "__main__":
    unittest.main()
