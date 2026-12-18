"""The animation that goes with the network effect: only when the display is configured for it (no hardware)."""
import os
import sys
import types
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from support import *  # noqa: F401,F403

FILE = "pitxu/lib/canvas_v2/visualizer.py"


class Config:
    def __init__(self, **values): self.values = values
    def get(self, key, default=None): return self.values.get(key, default)


def make(config, animation_ok=True):
    visualizer = methods_of(FILE, ["_animation_paints_while_networking"],
                            {"SHARED_NETWORK_BUSY": 7, "PainterQueue": types.SimpleNamespace(ANIMATIONS="animations")})()
    visualizer._xconfig = config
    visualizer.canvas = types.SimpleNamespace(DEVICE_CONFIG_PREFIX="lcd")
    visualizer.asked = []
    def paint(animation_name, prefix, flag, purpose):
        visualizer.asked.append((animation_name, prefix, flag, purpose))
        return "the paint" if animation_ok else None
    visualizer._animation_while_flag = paint
    return visualizer


class NetworkingAnimationTests(unittest.TestCase):

    def test_without_the_key_there_is_only_the_scanner(self):
        visualizer = make(Config())
        self.assertEqual(visualizer._animation_paints_while_networking(), {})
        self.assertEqual(visualizer.asked, [])

    def test_an_empty_key_is_the_same_as_none(self):
        self.assertEqual(make(Config(**{"lcd.effects.networking_animation": ""}))._animation_paints_while_networking(), {})

    def test_with_the_key_the_animation_lives_while_the_network_flag_is_up(self):
        visualizer = make(Config(**{"lcd.effects.networking_animation": "thinking"}))
        self.assertEqual(visualizer._animation_paints_while_networking(), {"animations": "the paint"})
        self.assertEqual(visualizer.asked[0][:3], ("thinking", "AnimationWhileNetworkingAnimationPaint", 7))

    def test_the_key_is_read_from_the_config_of_the_display_that_runs(self):
        visualizer = make(Config(**{"dsi_lcd.effects.networking_animation": "thinking"}))
        self.assertEqual(visualizer._animation_paints_while_networking(), {})

    def test_an_animation_that_is_not_available_leaves_the_scanner_alone(self):
        visualizer = make(Config(**{"lcd.effects.networking_animation": "nope"}), animation_ok=False)
        self.assertEqual(visualizer._animation_paints_while_networking(), {})


class NetworkingEffectTests(unittest.TestCase):
    """ `networking(with_animation=False)`: the scanner alone, what is in the animations area stays (the greeting at startup). """

    def paints(self, **kwargs):
        class BackgroundCommand:
            NETWORKING = "NETWORKING"
            def __init__(self, command): self.command = command
        visualizer = methods_of(FILE, ["networking", "_animation_paints_while_networking"], {
            "SHARED_NETWORK_BUSY": 7, "BackgroundCommand": BackgroundCommand,
            "PainterQueue": types.SimpleNamespace(ANIMATIONS="animations", BACKGROUND="background"),
            "PaintObject": lambda **kw: kw, "BackgroundPaint": lambda **kw: "the scanner"})()
        visualizer._xconfig = Config(**{"lcd.effects.networking_animation": "thinking"})
        visualizer.canvas = types.SimpleNamespace(DEVICE_CONFIG_PREFIX="lcd", COLOR_BLUE="blue")
        visualizer.macros_background = types.SimpleNamespace(draw_scanner_effect=None, scanner_loop_iterations=lambda: 3)
        visualizer.interaction_delays = {}
        visualizer._animation_while_flag = lambda *args: "the thinking"
        painted = []
        visualizer.painter = types.SimpleNamespace(paint=painted.append)
        visualizer.networking(**kwargs)
        return painted[0]["paints_by_queue"]

    def test_by_default_the_animation_goes_with_the_scanner(self):
        self.assertEqual(self.paints(), {"background": "the scanner", "animations": "the thinking"})

    def test_without_animation_there_is_only_the_scanner(self):
        self.assertEqual(self.paints(with_animation=False), {"background": "the scanner"})


if __name__ == "__main__":
    unittest.main()
