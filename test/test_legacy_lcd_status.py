"""The legacy SPI LCD has no status area: a status line asked to it is ignored, it does not raise (no hardware)."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from support import *  # noqa: F401,F403


class LegacyLcdStatusTests(unittest.TestCase):

    def test_show_status_line_does_nothing_and_does_not_raise(self):
        holder = methods_of("pitxu/lib/legacy/lcd/lcd.py", ["show_status_line"], {})()
        self.assertIsNone(holder.show_status_line({"text": "hello", "color": "light_blue"}))


if __name__ == "__main__":
    unittest.main()
