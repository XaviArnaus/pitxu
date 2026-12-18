"""A paint that waits behind another one is kept for its time once it is on screen, not from the moment it was asked for (no hardware)."""
import os
import sys
import time
import types
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from support import *  # noqa: F401,F403

try:
    from pitxu.lib.canvas_v2.painter.painter_area import PainterArea
    IMPORTED = True
except Exception as error:  # The painter needs the whole stack of the application: not every box has it.
    IMPORTED, WHY = False, error


class Paint:
    def __init__(self, name, flag=None):
        self.name, self.while_shared_memory_flag = name, flag
        self.final_screen_clearing = self.final_area_clearing = False
        self.command = types.SimpleNamespace(matches=lambda other: False)
        self.overwrite_current_interaction_with_same_type = False
    def get_cache_key(self): return self.name


def add(area, paint, seconds, fired):
    """ What Painter._set_interaction does with a paint that is kept for some seconds. """
    area.defer_timer(paint.name, seconds, lambda: fired.append(paint.name))
    area.paints.append(paint)
    area.start_due_timer()


@unittest.skipUnless(IMPORTED, "the painter needs the whole application")
class DeferredTimersTests(unittest.TestCase):

    def setUp(self):
        self.area, self.fired = PainterArea("foreground", "top_right"), []

    def tearDown(self):
        self.area.cancel_timers()

    def test_a_paint_that_is_the_current_one_starts_its_time_at_once(self):
        add(self.area, Paint("error"), 0.1, self.fired)
        self.assertIn("error", self.area.timers)
        time.sleep(0.25)
        self.assertEqual(self.fired, ["error"])

    def test_a_paint_that_waits_has_no_timer_running(self):
        self.area.paints.append(Paint("speaking", flag=1))
        add(self.area, Paint("error"), 0.1, self.fired)
        self.assertNotIn("error", self.area.timers)
        time.sleep(0.25)
        self.assertEqual(self.fired, [])   # its time did not run while it waited

    def test_its_time_starts_when_the_one_in_front_leaves(self):
        front = Paint("speaking", flag=1)
        self.area.paints.append(front)
        add(self.area, Paint("error"), 0.1, self.fired)
        self.assertTrue(self.area.remove(front, "test"))
        self.assertIn("error", self.area.timers)
        time.sleep(0.25)
        self.assertEqual(self.fired, ["error"])

    def test_a_paint_that_leaves_without_being_shown_takes_its_time_with_it(self):
        front, waiting = Paint("speaking", flag=1), Paint("error")
        self.area.paints.append(front)
        add(self.area, waiting, 0.1, self.fired)
        self.assertTrue(self.area.remove_waiting(waiting))
        self.assertEqual(self.area.deferred_timers, {})
        self.area.remove(front, "test")
        time.sleep(0.25)
        self.assertEqual(self.fired, [])

    def test_removing_the_current_one_does_not_start_a_timer_that_was_never_asked_for(self):
        self.area.paints.extend([Paint("a"), Paint("b")])
        self.area.remove(self.area.current(), "test")
        self.assertEqual(self.area.timers, {})

    def test_closing_the_area_forgets_what_was_waiting(self):
        self.area.paints.append(Paint("speaking", flag=1))
        add(self.area, Paint("error"), 0.1, self.fired)
        self.area.cancel_timers()
        self.assertEqual(self.area.deferred_timers, {})


if __name__ == "__main__":
    unittest.main()
