"""The status LED: which state wins for the inputs, what each state looks like (config), and that it never breaks the application."""
import os
import sys
import threading
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from support import *  # noqa: F401,F403

from pitxu.lib.abstract.pyxavi import PyXavi  # noqa: E402
from pitxu.lib.gpio import status_led  # noqa: E402
from pitxu.lib.gpio.status_led import MockedLed, StatusLed, parse_color, resolve_state  # noqa: E402


class Log:
    def __init__(self): self.lines = []
    def info(self, m): self.lines.append(("info", m))
    def warning(self, m): self.lines.append(("warning", m))
    def debug(self, m): self.lines.append(("debug", m))
    error = warning

    def warnings(self): return [m for kind, m in self.lines if kind == "warning"]


class Config:
    """ Dotted keys over a plain dict of values. """
    def __init__(self, **values): self.values = values
    def get(self, key, default=None): return self.values.get(key, default)


class Device:
    """ What the real LED would be told. """
    def __init__(self): self.calls, self.fail = [], False
    def _do(self, *call):
        if self.fail:
            raise RuntimeError("pin busy")
        self.calls.append(call)
    def still(self, color): self._do("still", color)
    def blink(self, color, on, off): self._do("blink", color, on, off)
    def off(self): self._do("off")
    def close(self): self.calls.append(("close",))


def fake_init(self, config=None, params=None):
    self._xconfig, self._xparams, self._xlog = config, params, Log()


def make(device=None, **config) -> StatusLed:
    with patch.object(PyXavi, "init_pyxavi", fake_init):
        led = StatusLed(config=Config(**config), device=device or Device())
    return led


GREEN, BLUE, RED, MAGENTA = (0, 1, 0), (0, 0, 1), (1, 0, 0), (1, 0, 1)


class ResolveTests(unittest.TestCase):

    def test_nothing_on_is_ok(self):
        self.assertEqual(resolve_state(set()), "ok")

    def test_the_priority_of_the_states(self):
        order = ["closing_failed", "closing", "error", "connection", "starting", "restarting", "chatbot", "network"]
        for index, state in enumerate(order):
            self.assertEqual(resolve_state(set(order[index:])), state)

    def test_idle_only_turns_ok_off_and_only_when_asked(self):
        self.assertEqual(resolve_state(set(), idle=True, off_when_idle=False), "ok")
        self.assertEqual(resolve_state(set(), idle=True, off_when_idle=True), "off")
        self.assertEqual(resolve_state({"connection"}, idle=True, off_when_idle=True), "connection")
        self.assertEqual(resolve_state({"chatbot"}, idle=True, off_when_idle=True), "chatbot")

    def test_colours(self):
        self.assertEqual(parse_color("Green"), GREEN)
        self.assertEqual(parse_color("yellow"), (1, 1, 0))
        self.assertEqual(parse_color([1, 0, 1]), (1, 0, 1))
        for wrong in ("orange", [1, 0], [2, 0, 0], None, 5):
            self.assertIsNone(parse_color(wrong))


class ShowTests(unittest.TestCase):

    def test_the_defaults(self):
        device = Device()
        led = make(device)
        led.set_input("chatbot", True)
        led.set_input("chatbot", False)
        led.set_input("connection", True)
        led.set_input("error", True)
        self.assertEqual(device.calls, [
            ("blink", GREEN, 0.5, 0.5),
            ("still", GREEN),
            ("blink", BLUE, 0.5, 0.5),
            ("blink", RED, 0.5, 0.5),
        ])

    def test_starting_restarting_and_closing_are_magenta_blinking_and_a_failed_closing_is_red(self):
        for name in ("starting", "restarting", "closing"):
            device = Device()
            led = make(device)
            led.set_input(name, True)
            self.assertEqual(device.calls, [("blink", MAGENTA, 0.5, 0.5)], name)
        device = Device()
        led = make(device)
        led.set_input("closing", True)
        led.set_input("closing_failed", True)
        self.assertEqual(device.calls[-1], ("blink", RED, 0.5, 0.5))

    def test_closing_wins_over_what_the_application_was_doing(self):
        device = Device()
        led = make(device)
        for name in ("connection", "error", "chatbot", "starting"):
            led.set_input(name, True)
        led.set_input("closing", True)
        self.assertEqual((led.state, device.calls[-1]), ("closing", ("blink", MAGENTA, 0.5, 0.5)))

    def test_the_first_state_is_shown_when_the_first_input_changes_it(self):
        device = Device()
        led = make(device)
        self.assertIsNone(led.state)
        led.set_input("idle", False)
        self.assertEqual(led.state, "ok")
        self.assertEqual(device.calls, [("still", GREEN)])

    def test_what_does_not_change_the_state_is_not_shown_again(self):
        device = Device()
        led = make(device)
        led.set_input("chatbot", True)
        led.set_input("network", True)           # the same look, with the same winner above it: nothing to do
        led.set_input("network", False)
        led.set_input("chatbot", True)
        self.assertEqual(device.calls, [("blink", GREEN, 0.5, 0.5)])

    def test_the_inputs_that_win_hide_the_others_until_they_go(self):
        device = Device()
        led = make(device)
        led.set_input("chatbot", True)
        led.set_input("connection", True)
        self.assertEqual(led.state, "connection")
        led.set_input("connection", False)
        self.assertEqual(led.state, "chatbot")
        led.set_input("chatbot", False)
        self.assertEqual(led.state, "ok")

    def test_an_input_that_does_not_exist_is_a_mistake_of_the_caller(self):
        with self.assertRaises(ValueError):
            make().set_input("sleepy", True)

    def test_the_off_when_idle_flag(self):
        for flag, expected in ((True, "off"), (False, "ok")):
            led = make(**{"gpio.leds.off_when_idle": flag})
            led.set_input("idle", True)
            self.assertEqual(led.state, expected, flag)
        led = make(**{"gpio.leds.off_when_idle": True})
        led.set_input("idle", True)
        led.set_input("connection", True)
        self.assertEqual(led.state, "connection")
        led.set_input("connection", False)
        self.assertEqual(led.state, "off")
        led.set_input("idle", False)
        self.assertEqual(led.state, "ok")

    def test_off_is_off(self):
        device = Device()
        led = make(device, **{"gpio.leds.off_when_idle": True})
        led.set_input("idle", True)
        self.assertEqual(device.calls, [("off",)])


class ConfigTests(unittest.TestCase):

    def test_the_config_changes_the_look_of_a_state(self):
        device = Device()
        led = make(device, **{"gpio.leds.states": {"connection": {"color": "magenta", "mode": "still"}, "ok": {"mode": "off"}},
                              "gpio.leds.blink.on_seconds": 0.2, "gpio.leds.blink.off_seconds": 1.0})
        led.set_input("connection", True)
        led.set_input("connection", False)
        led.set_input("chatbot", True)
        self.assertEqual(device.calls, [("still", (1, 0, 1)), ("off",), ("blink", GREEN, 0.2, 1.0)])

    def test_a_wrong_value_falls_back_to_the_default_and_says_it(self):
        device = Device()
        led = make(device, **{"gpio.leds.states": {"connection": {"color": "orange", "mode": "flash"}}})
        led.set_input("connection", True)
        self.assertEqual(device.calls, [("blink", BLUE, 0.5, 0.5)])
        self.assertEqual(len(led._xlog.warnings()), 2)

    def test_the_mocked_led_is_chosen_when_both_mocks_are_on(self):
        with patch.object(PyXavi, "init_pyxavi", fake_init):
            led = StatusLed(config=Config(**{"gpio.mock": True, "gpio.leds.mock": True}))
        self.assertIsInstance(led._device, MockedLed)
        led.set_input("chatbot", True)
        self.assertTrue(any("(mock) LED blinking" in m for kind, m in led._xlog.lines))

    def test_the_real_led_takes_the_pins_and_the_polarity_of_the_config(self):
        built = {}

        class FakeGpiozero:
            def __init__(self, **kwargs): built.update(kwargs)

        with patch.object(status_led, "GpiozeroLed", FakeGpiozero), patch.object(PyXavi, "init_pyxavi", fake_init):
            StatusLed(config=Config(**{"gpio.mock": False, "gpio.leds.pins": {"red": 1, "green": 2, "blue": 3},
                                       "gpio.leds.active_high": True}))
            self.assertEqual(built, {"red": 1, "green": 2, "blue": 3, "active_high": True})
            StatusLed(config=Config())
            self.assertEqual(built, {"red": 25, "green": 24, "blue": 23, "active_high": False})


class SafetyTests(unittest.TestCase):

    def test_a_device_that_fails_never_breaks_the_caller(self):
        device = Device()
        device.fail = True
        led = make(device)
        led.set_input("chatbot", True)
        self.assertEqual(led.state, "chatbot")
        self.assertTrue(led._xlog.warnings())

    def test_close_leaves_it_off_and_releases_it_once(self):
        device = Device()
        led = make(device)
        led.set_input("chatbot", True)
        led.close()
        led.close()
        self.assertEqual(device.calls[-2:], [("off",), ("close",)])
        self.assertEqual(sum(1 for call in device.calls if call == ("close",)), 1)

    def test_nothing_is_shown_after_closing(self):
        device = Device()
        led = make(device)
        led.close()
        before = list(device.calls)
        led.set_input("error", True)
        led.report_error(0.01)
        self.assertEqual(device.calls, before)

    def test_it_can_be_used_from_several_threads(self):
        device = Device()
        led = make(device)

        def work(name):
            for index in range(200):
                led.set_input(name, index % 2 == 0)

        threads = [threading.Thread(target=work, args=(name,)) for name in ("chatbot", "network", "connection")]
        [thread.start() for thread in threads]
        [thread.join() for thread in threads]
        self.assertIn(led.state, ("ok", "chatbot", "connection"))


class ErrorTests(unittest.TestCase):

    def test_the_error_lasts_the_time_given_and_then_goes(self):
        led = make()
        led.report_error(0.05)
        self.assertEqual(led.state, "error")
        time.sleep(0.3)
        self.assertEqual(led.state, "ok")
        self.assertFalse(led.is_input_on("error"))

    def test_a_new_error_extends_the_time(self):
        led = make()
        led.report_error(0.2)
        time.sleep(0.12)
        led.report_error(0.2)
        time.sleep(0.12)
        self.assertEqual(led.state, "error")
        time.sleep(0.4)
        self.assertEqual(led.state, "ok")

    def test_the_default_time_is_the_one_of_the_config(self):
        led = make(**{"gpio.leds.error_seconds": 0.05})
        led.report_error()
        time.sleep(0.3)
        self.assertEqual(led.state, "ok")

    def test_closing_cancels_the_timer(self):
        led = make()
        led.report_error(60)
        led.close()
        self.assertIsNone(led._error_timer)


if __name__ == "__main__":
    unittest.main()
