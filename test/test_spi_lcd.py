"""The SPI LCD display: what it ignores when the layout has no area for it, and its mocked device (no hardware)."""
import os
import sys
import tempfile
import types
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from support import *  # noqa: F401,F403

from PIL import Image

try:
    from pitxu.lib.canvas_v2.layout_info import DisplayArea
    from pitxu.lib.spi_lcd.spi_lcd import SpiLcd
    from pitxu.lib.spi_lcd.device_wrapper import DeviceWrapper
    IMPORTED = True
except Exception as error:  # The display needs the whole stack of the application: not every box has it.
    IMPORTED, WHY = False, error


class Log:
    def __init__(self): self.warnings = []
    def info(self, m): pass
    debug = error = info
    def warning(self, m): self.warnings.append(m)


def make_display(enabled_areas):
    display = object.__new__(SpiLcd)
    display._xlog = Log()
    display._log_debug = lambda message: None
    display.interaction_delays = {}
    display.canvas = types.SimpleNamespace(FONT_SIZE_MEDIUM=24, FONT_SIZE_BIG=28)
    calls = []
    # Whatever the Visualizer is asked, it records it.
    display.visualizer = types.SimpleNamespace(
        enabled_areas=list(enabled_areas),
        **{name: (lambda *a, _n=name, **k: calls.append(_n)) for name in (
            "arbitrary_text", "arbitrary_text_while_speaking", "arbitrary_text_while_idle", "error", "startup_initial", "show_status_line", "clear_foreground",
            "code_block", "text_block", "thinking", "speaking", "networking", "holding_percentage", "clear_background")})
    display.calls = calls
    return display


@unittest.skipUnless(IMPORTED, "the display needs the whole application")
class PortraitDisplayTests(unittest.TestCase):

    def setUp(self):
        self.display = make_display([DisplayArea.ANIMATIONS, DisplayArea.BACKGROUND])

    def test_the_texts_and_the_status_are_not_shown(self):
        self.display.show_arbitrary_text_on_foreground({"text": "hello"})
        self.display.show_arbitrary_text_while_speaking({"text": "hello"})
        self.display.show_arbitrary_icon_on_foreground({"icon": "x", "text": "HOLD AND SPEAK", "color": None})
        self.display.show_arbitrary_text_while_networking({"text": "hello"})
        self.display.show_code_block({"code": "print(1)"})
        self.display.show_text_block({"text": "hello"})
        self.display.show_startup()
        self.display.startup_with_phase({"phase": 1, "text": "x"})
        self.display.show_status_line({"entries": [("a", "blue")]})
        self.display.clear_status()
        self.display.clear_foreground()
        self.assertEqual(self.display.calls, [])

    def test_what_the_display_never_had_is_ignored_too(self):
        # They are not even in the DSI display: the Client asks for them, and they must not raise.
        self.display.show("text")
        self.display.show_arbitrary_image_while_speaking({})
        self.display.splash_ready()
        self.display.init_phase(1, "text")
        self.assertEqual(self.display.calls, [])

    def test_the_idle_shows_the_sleeping_animation_without_the_text(self):
        seen = []
        self.display.visualizer.arbitrary_text_while_idle = lambda params, with_text=True: seen.append((params, with_text))
        self.display.show_arbitrary_text_while_idle({"text": "wifi", "header": "Idle"})
        self.assertEqual(len(seen), 1)
        self.assertFalse(seen[0][1])
        # The same time as the text would be there.
        self.assertEqual(seen[0][0]["for_seconds"], 15.0)

    def test_an_error_is_not_shown_but_it_is_not_lost_either(self):
        self.display.show_error("I can't connect", 5)
        self.assertEqual(self.display.calls, [])
        self.assertEqual(len(self.display._xlog.warnings), 1)
        self.assertIn("I can't connect", self.display._xlog.warnings[0])

    def test_the_animations_and_the_background_work_as_in_the_other_display(self):
        self.display.show_thinking()
        self.display.show_speaking()
        self.display.show_networking()
        self.display.interaction_holding_percentage(50)
        self.display.clear_background()
        self.assertEqual(self.display.calls, ["thinking", "speaking", "networking", "holding_percentage", "clear_background"])


@unittest.skipUnless(IMPORTED, "the display needs the whole application")
class GridDisplayTests(unittest.TestCase):
    """ With a layout that has all the areas (a bigger SPI LCD), it behaves as the DSI display. """

    def setUp(self):
        self.display = make_display([DisplayArea.ANIMATIONS, DisplayArea.BACKGROUND, DisplayArea.MESSAGES, DisplayArea.STATUS])

    def test_the_foreground_reaches_the_visualizer(self):
        self.display.show_arbitrary_text_on_foreground({"text": "hello"})
        self.display.show_error("oops", 3)
        self.display.show_status_line({"entries": []})
        self.assertEqual(self.display.calls, ["arbitrary_text", "error", "show_status_line"])

    def test_the_idle_text_is_shown_with_the_animation(self):
        self.display.show_arbitrary_text_while_idle({"text": "wifi"})
        self.assertEqual(self.display.calls, ["arbitrary_text_while_idle"])

    def test_nothing_is_ignored_so_nothing_is_warned(self):
        self.display.show_error("oops", 3)
        self.assertEqual(self.display._xlog.warnings, [])


@unittest.skipUnless(IMPORTED, "the display needs the whole application")
class MockedDeviceTests(unittest.TestCase):

    def make(self, folder):
        config = Config(params={"storage": {"path": folder + "/"}, "lcd": {"mock": True, "size": {"x": 240, "y": 280}}})
        return DeviceWrapper(config=config, params=Dictionary({"device_config_prefix": "lcd"}))

    def test_it_stores_the_whole_frame_even_if_only_a_region_changed(self):
        with tempfile.TemporaryDirectory() as folder:
            device = self.make(folder)
            image = Image.new("RGBA", (240, 280), (255, 165, 0, 255))
            device.display(image, region=(0, 0, 10, 10))
            stored = Image.open(os.path.join(folder, "mocked", "lcd", "_latest.png"))
            self.assertEqual(stored.size, (240, 280))

    def test_it_clears_with_a_black_image_of_the_given_size(self):
        with tempfile.TemporaryDirectory() as folder:
            device = self.make(folder)
            device.clear(screen_size=(240, 280))
            stored = Image.open(os.path.join(folder, "mocked", "lcd", "_latest.png")).convert("RGB")
            self.assertEqual(stored.getpixel((5, 5)), (0, 0, 0))

    def test_the_brightness_is_remembered_and_applied(self):
        with tempfile.TemporaryDirectory() as folder:
            device = self.make(folder)
            self.assertTrue(device.set_brightness(5))
            self.assertEqual(device._mocked_brightness, 5)


if __name__ == "__main__":
    unittest.main()
