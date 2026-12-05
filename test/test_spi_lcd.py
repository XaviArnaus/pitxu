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


class DisplayConfig:
    def __init__(self, **values): self.values = values
    def get(self, key, default=None): return self.values.get(key, default)


def make_display(enabled_areas, profile="portrait", **config):
    display = object.__new__(SpiLcd)
    display._xconfig = DisplayConfig(**config)
    display._config_prefix = lambda: "lcd"
    display._xlog = Log()
    display._log_debug = lambda message: None
    display.interaction_delays = {}
    display.canvas = types.SimpleNamespace(FONT_SIZE_MEDIUM=24, FONT_SIZE_BIG=28)
    calls = []
    # Whatever the Visualizer is asked, it records it.
    display.visualizer = types.SimpleNamespace(
        enabled_areas=list(enabled_areas), layout_profile=profile,
        **{name: (lambda *a, _n=name, **k: calls.append(_n)) for name in (
            "arbitrary_text", "arbitrary_text_while_speaking", "arbitrary_while_user_speaking", "arbitrary_text_while_idle", "error", "startup_initial", "show_status_line", "clear_foreground",
            "code_block", "code_block_while_speaking", "text_block", "text_block_while_speaking", "thinking", "speaking", "networking", "holding_percentage", "clear_background")})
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
        self.display.show_error("I can't connect")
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
        self.display = make_display([DisplayArea.ANIMATIONS, DisplayArea.BACKGROUND, DisplayArea.MESSAGES, DisplayArea.STATUS], profile="grid")

    def test_the_foreground_reaches_the_visualizer(self):
        self.display.show_arbitrary_text_on_foreground({"text": "hello"})
        self.display.show_error("oops")
        self.display.show_status_line({"entries": []})
        self.assertEqual(self.display.calls, ["arbitrary_text", "error", "show_status_line"])

    def test_the_idle_text_is_shown_with_the_animation(self):
        self.display.show_arbitrary_text_while_idle({"text": "wifi"})
        self.assertEqual(self.display.calls, ["arbitrary_text_while_idle"])

    def test_nothing_is_ignored_so_nothing_is_warned(self):
        self.display.show_error("oops")
        self.assertEqual(self.display._xlog.warnings, [])


@unittest.skipUnless(IMPORTED, "the display needs the whole application")
class MessagesInTopTests(unittest.TestCase):
    """ A portrait screen whose layout gives the top area to the messages: only what `lcd.messages.allowed` says is shown. """

    AREAS = [DisplayArea.ANIMATIONS, DisplayArea.BACKGROUND, DisplayArea.MESSAGES]

    def ask_for_everything(self, display):
        display.show_arbitrary_text_on_foreground({"text": "hello"})
        display.show_arbitrary_text_while_speaking({"text": "sunny"})
        display.show_arbitrary_icon_on_foreground({"icon": "x", "text": "HOLD", "color": None})
        display.show_error("oops")
        display.show_code_block({"code": "print(1)"})
        display.show_code_block_while_speaking({"code": "print(1)"})
        display.show_text_block({"text": "long"})
        display.show_text_block_while_speaking({"text": "long"})
        display.show_startup()
        display.startup_with_phase({"phase": 1, "text": "x"})
        display.show("text")
        display.clear_foreground()

    def test_by_default_the_short_ones_are_shown_and_the_long_ones_and_the_startup_are_not(self):
        display = make_display(self.AREAS)
        self.ask_for_everything(display)
        self.assertEqual(display.calls, ["arbitrary_text", "arbitrary_text_while_speaking", "error", "clear_foreground"])

    def test_what_the_dsi_display_does_not_implement_is_never_called_even_if_allowed(self):
        # The base class only raises: the icon of the Client and the text while networking must not reach it.
        display = make_display(self.AREAS, **{"lcd.messages.allowed": ["text", "icon", "startup"]})
        display.show_arbitrary_icon_on_foreground({"icon": "x", "text": "HOLD", "color": None})
        display.show_arbitrary_text_while_networking({"text": "x"})
        display.show("text")
        display.show_arbitrary_image_while_speaking({})
        display.splash_ready()
        self.assertEqual(display.calls, [])

    def test_the_icon_while_the_user_speaks_goes_when_icons_are_allowed(self):
        display = make_display(self.AREAS, **{"lcd.messages.allowed": ["icon"]})
        display.show_arbitrary_icon_on_foreground_while_user_speaking({"icon": "x"})
        self.assertEqual(display.calls, ["arbitrary_while_user_speaking"])

    def test_what_is_configured_is_what_is_shown(self):
        display = make_display(self.AREAS, **{"lcd.messages.allowed": ["error"]})
        self.ask_for_everything(display)
        self.assertEqual(display.calls, ["error", "clear_foreground"])

    def test_the_blocks_can_be_allowed_when_wanted(self):
        display = make_display(self.AREAS, **{"lcd.messages.allowed": ["text_block", "code_block"]})
        self.ask_for_everything(display)
        self.assertEqual(display.calls, ["code_block", "code_block_while_speaking", "text_block", "text_block_while_speaking", "clear_foreground"])

    def test_with_nothing_allowed_nothing_is_shown_not_even_the_clearing(self):
        display = make_display(self.AREAS, **{"lcd.messages.allowed": []})
        self.ask_for_everything(display)
        self.assertEqual(display.calls, [])

    def test_a_dropped_error_is_still_a_warning(self):
        display = make_display(self.AREAS, **{"lcd.messages.allowed": ["text"]})
        display.show_error("I can't connect")
        self.assertEqual(display.calls, [])
        self.assertIn("I can't connect", display._xlog.warnings[0])

    def test_the_idle_text_goes_only_if_it_is_allowed(self):
        seen = []
        for allowed in (None, ["text", "idle_text"]):
            display = make_display(self.AREAS, **({} if allowed is None else {"lcd.messages.allowed": allowed}))
            display.visualizer.arbitrary_text_while_idle = lambda params, with_text=True: seen.append(with_text)
            display.show_arbitrary_text_while_idle({"text": "wifi"})
        # By default only the animation (without the text); allowed, it is the parent's way: with the text.
        self.assertEqual(seen, [False, True])

    def test_a_wrong_configuration_is_refused_with_the_name_of_the_key(self):
        for wrong in (["text", "weather"], "text"):
            display = make_display(self.AREAS, **{"lcd.messages.allowed": wrong})
            with self.assertRaises(ValueError) as raised:
                display.show_error("oops")
            self.assertIn("lcd.messages.allowed", str(raised.exception))

    def test_without_the_area_the_list_makes_no_difference(self):
        display = make_display([DisplayArea.ANIMATIONS, DisplayArea.BACKGROUND], **{"lcd.messages.allowed": ["text", "error"]})
        self.ask_for_everything(display)
        self.assertEqual(display.calls, [])

    def test_an_error_keeps_its_place_while_it_lasts(self):
        display = make_display(self.AREAS)
        display.show_error("oops")
        display.show_arbitrary_text_on_foreground({"text": "sunny"})
        display.show_arbitrary_text_while_speaking({"text": "sunny"})
        self.assertEqual(display.calls, ["error"])
        # Not even logged as a warning: it is not an error that was lost.
        self.assertEqual(display._xlog.warnings, [])

    def test_the_texts_are_shown_again_when_the_error_is_over(self):
        display = make_display(self.AREAS)
        display.show_error("oops")
        display._error_protected_until = 0.0   # the time of the error passed
        display.show_arbitrary_text_on_foreground({"text": "sunny"})
        self.assertEqual(display.calls, ["error", "arbitrary_text"])

    def test_another_error_is_not_held_back_by_an_error(self):
        display = make_display(self.AREAS)
        display.show_error("oops")
        display.show_error("again")
        self.assertEqual(display.calls, ["error", "error"])

    def test_an_error_that_is_not_shown_protects_nothing(self):
        for config in ({"lcd.messages.allowed": ["text"]}, {"lcd.messages.allowed": []}):
            display = make_display(self.AREAS, **config)
            display.show_error("oops")
            display.calls.clear()
            display.show_arbitrary_text_on_foreground({"text": "sunny"})
            self.assertEqual(display.calls, ["arbitrary_text"] if config["lcd.messages.allowed"] else [], config)
        display = make_display([DisplayArea.ANIMATIONS, DisplayArea.BACKGROUND])
        display.show_error("oops")
        self.assertEqual(display._error_protected_until, 0.0)

    def test_the_protection_lasts_as_long_as_the_error(self):
        display = make_display(self.AREAS)
        display.interaction_delays = {"error": 0.2}
        display.show_error("oops")
        display.show_arbitrary_text_on_foreground({"text": "early"})
        import time as real_time
        real_time.sleep(0.25)
        display.show_arbitrary_text_on_foreground({"text": "late"})
        self.assertEqual(display.calls, ["error", "arbitrary_text"])

    def test_every_error_stays_the_time_of_the_config(self):
        for delays, expected in (({}, 5.0), ({"error": 8.0}, 8.0), ({"error": None}, 5.0)):
            display = make_display(self.AREAS)
            display.interaction_delays = delays
            seen = []
            display.visualizer.error = lambda params: seen.append(params["for_seconds"])
            display.show_error("oops")
            self.assertEqual(seen, [expected], delays)

    def test_the_protection_is_as_long_as_the_time_of_the_config(self):
        display = make_display(self.AREAS)
        display.interaction_delays = {"error": 30.0}
        before = __import__("time").monotonic()
        display.show_error("oops")
        self.assertGreaterEqual(display._error_protected_until - before, 29.9)

    def test_a_grid_screen_shows_everything_when_nothing_is_configured(self):
        display = make_display(self.AREAS + [DisplayArea.STATUS], profile="grid")
        display.show_code_block({"code": "x"})
        display.show_startup()
        self.assertEqual(display.calls, ["code_block", "startup_initial"])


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
