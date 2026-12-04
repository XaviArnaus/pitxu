"""The queues that show nothing put nothing on the screen, instead of an empty frame that is merged on every iteration (no hardware)."""
import os
import sys
import types
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from support import *  # noqa: F401,F403

PAINTER = "pitxu/lib/canvas_v2/painter/painter.py"
VISUALIZER = "pitxu/lib/canvas_v2/visualizer.py"

PainterQueue = types.SimpleNamespace(
    BACKGROUND="background", ANIMATIONS="animations", STATUS="status", FOREGROUND="foreground",
    BUTTONS_LEFT="buttons_left", BUTTONS_RIGHT="buttons_right", OVERALL="overall")
DisplayArea = types.SimpleNamespace(
    ANIMATIONS="top_left", BACKGROUND="center_left", MESSAGES="top_right", STATUS="status",
    BUTTONS_LEFT="buttons_left", BUTTONS_RIGHT="buttons_right", OVERALL="full_screen")

POSITION_TO_QUEUE = {
    DisplayArea.ANIMATIONS: PainterQueue.ANIMATIONS,
    DisplayArea.BACKGROUND: PainterQueue.BACKGROUND,
    DisplayArea.MESSAGES: PainterQueue.FOREGROUND,
    DisplayArea.STATUS: PainterQueue.STATUS,
    DisplayArea.BUTTONS_LEFT: PainterQueue.BUTTONS_LEFT,
    DisplayArea.BUTTONS_RIGHT: PainterQueue.BUTTONS_RIGHT,
    DisplayArea.OVERALL: PainterQueue.OVERALL,
}
ALL_AREAS = list(POSITION_TO_QUEUE.keys())


class Timings:
    def __init__(self): self.measured = []
    def measure(self, name):
        self.measured.append(name)
        import contextlib
        return contextlib.nullcontext()


def make_painter(without_empty_frame):
    painter = methods_of(PAINTER, ["_contribution_when_nothing_to_paint"],
                         {"Image": types.SimpleNamespace(Image=object), "PainterQueue": PainterQueue})()
    painter._queues_without_empty_frame = {PainterQueue.OVERALL, *without_empty_frame}
    painter._log_debug = lambda message: None
    painter.timings = Timings()
    painter._empty_image_for_queue = lambda queue_name: f"empty:{queue_name}"
    return painter


class ContributionTests(unittest.TestCase):

    def test_overall_has_nothing_to_show_even_if_none_is_listed(self):
        self.assertEqual(make_painter([])._contribution_when_nothing_to_paint("overall"), (None, ("nothing",)))

    def test_a_listed_queue_has_nothing_to_show(self):
        painter = make_painter(["foreground"])
        self.assertEqual(painter._contribution_when_nothing_to_paint("foreground"), (None, ("nothing",)))
        self.assertEqual(painter.timings.measured, [])

    def test_the_rest_keep_their_empty_frame(self):
        painter = make_painter(["foreground"])
        self.assertEqual(painter._contribution_when_nothing_to_paint("animations"), ("empty:animations", ("empty",)))
        self.assertEqual(painter.timings.measured, ["empty_frame:animations"])


class VisualizerQueuesTests(unittest.TestCase):

    def queues(self, enabled, messages_in_top=False):
        function = methods_of(VISUALIZER, ["_queues_without_empty_frame"],
                              {"PainterQueue": PainterQueue, "DisplayArea": DisplayArea})._queues_without_empty_frame
        return function(POSITION_TO_QUEUE, enabled, messages_in_top)

    def test_a_layout_that_shows_every_area_only_skips_overall(self):
        self.assertEqual(self.queues(ALL_AREAS), ["overall"])

    def test_the_areas_that_are_not_shown_are_skipped(self):
        enabled = [DisplayArea.ANIMATIONS, DisplayArea.BACKGROUND, DisplayArea.OVERALL]
        self.assertEqual(
            sorted(self.queues(enabled)),
            sorted(["overall", "foreground", "status", "buttons_left", "buttons_right"]))

    def test_the_messages_over_the_animations_are_skipped(self):
        enabled = [DisplayArea.ANIMATIONS, DisplayArea.BACKGROUND, DisplayArea.MESSAGES, DisplayArea.OVERALL]
        queues = self.queues(enabled, messages_in_top=True)
        self.assertIn("foreground", queues)
        self.assertNotIn("animations", queues)
        self.assertNotIn("background", queues)

    def test_the_messages_that_have_their_own_area_keep_their_frame(self):
        queues = self.queues(ALL_AREAS, messages_in_top=False)
        self.assertNotIn("foreground", queues)

    def test_overall_is_only_once(self):
        self.assertEqual(self.queues([]).count("overall"), 1)


if __name__ == "__main__":
    unittest.main()
