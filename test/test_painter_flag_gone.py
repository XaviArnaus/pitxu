"""The Painter takes away what lives by a flag that is not up any more, whatever happened to its removal callback (no hardware)."""
import os
import sys
import types
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from support import *  # noqa: F401,F403

FILE = "pitxu/lib/canvas_v2/painter/painter.py"


class Paint:
    def __init__(self, name, flag=None, value=True):
        self.name, self.while_shared_memory_flag, self.while_shared_memory_flag_value = name, flag, value


class Area:
    def __init__(self, *paints): self.paints = list(paints)
    def current(self): return self.paints[0] if self.paints else None
    def remove_waiting(self, paint):
        if self.current() is paint or paint not in self.paints: return False
        self.paints.remove(paint); return True


def make(areas, flags):
    painter = methods_of(FILE, ["_drop_paints_whose_flag_is_gone", "_flag_is_gone"], {"BasePaint": object})()
    painter.areas = areas
    painter.painter_shared_memory = types.SimpleNamespace(shared_memory=types.SimpleNamespace(read_shared_memory_flag=lambda flag: flags[flag]))
    painter.removed = []
    painter._remove_interaction = lambda interaction, queue_name: (painter.removed.append(interaction.name), areas[queue_name].paints.remove(interaction))
    painter._log_debug = lambda message: None
    painter.timings = types.SimpleNamespace(count=lambda key: None)
    return painter


class FlagGoneTests(unittest.TestCase):

    def test_the_current_paint_whose_flag_is_down_is_removed(self):
        scanner = Paint("scanner", flag=1)
        painter = make({"background": Area(scanner)}, {1: False})
        painter._drop_paints_whose_flag_is_gone()
        self.assertEqual(painter.removed, ["scanner"])

    def test_the_paint_that_waits_behind_is_removed_too(self):
        # The scanner in front never left, the mouth that came after it waits behind, and its flag goes down.
        scanner, mouth = Paint("scanner", flag=1), Paint("mouth", flag=2)
        area = Area(scanner, mouth)
        painter = make({"background": area}, {1: True, 2: False})
        painter._drop_paints_whose_flag_is_gone()
        self.assertEqual(area.paints, [scanner])

    def test_what_has_its_flag_up_stays(self):
        scanner = Paint("scanner", flag=1)
        area = Area(scanner)
        painter = make({"background": area}, {1: True})
        painter._drop_paints_whose_flag_is_gone()
        self.assertEqual(area.paints, [scanner])
        self.assertEqual(painter.removed, [])

    def test_the_value_to_wait_for_can_be_false(self):
        idle_paint = Paint("quiet", flag=1, value=False)
        painter = make({"background": Area(idle_paint)}, {1: True})
        painter._drop_paints_whose_flag_is_gone()
        self.assertEqual(painter.removed, ["quiet"])

    def test_the_paints_without_a_flag_are_never_touched(self):
        bar = Paint("bar")
        area = Area(bar)
        painter = make({"background": area}, {})
        painter._drop_paints_whose_flag_is_gone()
        self.assertEqual(area.paints, [bar])


class AreaFreeTests(unittest.TestCase):
    """ A paint whose flag is down is on its way out: it does not keep the area from being free. """

    def make(self, areas, flags, queued=()):
        painter = methods_of(FILE, ["is_area_free", "_flag_is_gone"], {"IntermediatePainterQueueAction": types.SimpleNamespace(SET="set", REMOVE="remove"), "BasePaint": object, "PainterQueue": str})()
        painter.areas = areas
        painter.painter_shared_memory = types.SimpleNamespace(shared_memory=types.SimpleNamespace(read_shared_memory_flag=lambda flag: flags[flag]))
        painter.intermediate_interactions_queue = list(queued)
        return painter

    def test_an_empty_area_is_free(self):
        self.assertTrue(self.make({"animations": Area()}, {}).is_area_free("animations"))

    def test_a_paint_without_flag_keeps_it_busy(self):
        self.assertFalse(self.make({"animations": Area(Paint("bar"))}, {}).is_area_free("animations"))

    def test_a_paint_whose_flag_is_up_keeps_it_busy(self):
        self.assertFalse(self.make({"animations": Area(Paint("speaking", flag=1))}, {1: True}).is_area_free("animations"))

    def test_a_paint_whose_flag_is_down_does_not(self):
        self.assertTrue(self.make({"animations": Area(Paint("speaking", flag=1))}, {1: False}).is_area_free("animations"))

    def test_one_paint_that_stays_is_enough_to_be_busy(self):
        area = Area(Paint("speaking", flag=1), Paint("bar"))
        self.assertFalse(self.make({"animations": area}, {1: False}).is_area_free("animations"))

    def test_a_paint_that_waits_to_be_processed_still_counts(self):
        painter = self.make({"animations": Area(Paint("speaking", flag=1))}, {1: False}, queued=[("set", "animations", object())])
        self.assertFalse(painter.is_area_free("animations"))
        # Another queue's request is not about this area.
        painter = self.make({"animations": Area(), "background": Area()}, {}, queued=[("set", "background", object())])
        self.assertTrue(painter.is_area_free("animations"))

    def test_a_flag_that_can_not_be_read_does_not_free_the_area(self):
        painter = self.make({"animations": Area(Paint("speaking", flag=1))}, {})
        self.assertFalse(painter.is_area_free("animations"))


if __name__ == "__main__":
    unittest.main()
