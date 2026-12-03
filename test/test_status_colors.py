import os
import re
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from support import *  # noqa: F401,F403
from pitxu.lib.canvas_v2.canvas import Canvas  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def luminance(rgb) -> float:
    """ Relative luminance (WCAG) of an sRGB color. """
    def channel(c):
        c = c / 255
        return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4
    r, g, b = (channel(c) for c in rgb[:3])
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contrast_on_black(rgb) -> float:
    return (luminance(rgb) + 0.05) / 0.05


class StatusColorsTest(unittest.TestCase):

    def test_light_blue_reads_on_a_black_background(self):
        # Pure blue is about 2.4:1 over black (hard to read); a text needs at least 7:1 (WCAG AAA).
        self.assertLess(contrast_on_black(Canvas.COLOR_CODES["blue"]["RGBA"]), 3)
        self.assertGreaterEqual(contrast_on_black(Canvas.COLOR_CODES["light_blue"]["RGBA"]), 7)

    def test_it_is_still_blue_not_white(self):
        r, g, b, _ = Canvas.COLOR_CODES["light_blue"]["RGBA"]
        self.assertGreaterEqual(b, r + 30)
        self.assertGreater(b, g)

    def test_it_exists_in_every_color_mode(self):
        for mode in ("1", "L", "RGB", "RGBA"):
            self.assertIn(mode, Canvas.COLOR_CODES["light_blue"])

    def test_the_status_lines_of_main_do_not_use_the_pure_blue(self):
        with open(os.path.join(ROOT, "pitxu", "main.py"), encoding="utf-8") as f:
            source = f.read()
        self.assertEqual([], re.findall(r'add_new_status_line\([^\n]*color="blue"', source))


if __name__ == "__main__":
    unittest.main()
