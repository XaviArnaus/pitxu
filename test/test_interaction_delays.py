"""The delays of the effects that have their own speed reach the display only when they are configured (no hardware)."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from support import *  # noqa: F401,F403

FILE = "pitxu/lib/interaction/interaction.py"


class Config:
    def __init__(self, **values): self.values = values
    def key_exists(self, key): return key in self.values
    def get(self, key, default=None): return self.values.get(key, default)


def make(**values):
    interaction = methods_of(FILE, ["_extra_frame_delays"], {})()
    interaction.EXTRA_FRAME_DELAYS = ("networking", "emotion", "listening",
                                      "foreground_notification", "idle_status_foreground_notification",
                                      "error", "code_block", "text_block")
    interaction._xconfig = Config(**values)
    return interaction


class ExtraDelaysTests(unittest.TestCase):

    def test_only_what_is_configured_goes(self):
        interaction = make(**{"lcd.delays.networking": 0.1, "lcd.delays.thinking": 0.05})
        self.assertEqual(interaction._extra_frame_delays("lcd"), {"networking": 0.1})

    def test_the_three_of_them(self):
        interaction = make(**{"lcd.delays.networking": 0.1, "lcd.delays.emotion": 0.04, "lcd.delays.listening": 0.03})
        self.assertEqual(interaction._extra_frame_delays("lcd"), {"networking": 0.1, "emotion": 0.04, "listening": 0.03})

    def test_the_notification_durations_go_too(self):
        interaction = make(**{"lcd.delays.foreground_notification": 3.0, "lcd.delays.idle_status_foreground_notification": 15.0})
        self.assertEqual(interaction._extra_frame_delays("lcd"),
                         {"foreground_notification": 3.0, "idle_status_foreground_notification": 15.0})

    def test_the_duration_of_the_errors_and_the_blocks_go_too(self):
        interaction = make(**{"dsi_lcd.delays.error": 5.0, "dsi_lcd.delays.code_block": 10.0, "dsi_lcd.delays.text_block": 12.0})
        self.assertEqual(interaction._extra_frame_delays("dsi_lcd"), {"error": 5.0, "code_block": 10.0, "text_block": 12.0})

    def test_nothing_configured_leaves_the_defaults_as_they_were(self):
        self.assertEqual(make()._extra_frame_delays("lcd"), {})

    def test_each_display_has_its_own(self):
        interaction = make(**{"dsi_lcd.delays.networking": 0.2})
        self.assertEqual(interaction._extra_frame_delays("lcd"), {})
        self.assertEqual(interaction._extra_frame_delays("dsi_lcd"), {"networking": 0.2})


if __name__ == "__main__":
    unittest.main()
