"""The backlight PWM only lives while the level is between 0 and 100, and its frequency is configurable (no hardware)."""
import os
import sys
import types
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from support import *  # noqa: F401,F403

FILE = "pitxu/lib/spi_lcd/st7789.py"
LED_PIN = 15


class Pwm:
    def __init__(self, calls, pin, hz):
        self.calls = calls
        calls.append(("PWM", pin, hz))
    def start(self, duty): self.calls.append(("start", duty))
    def ChangeDutyCycle(self, duty): self.calls.append(("duty", duty))
    def stop(self): self.calls.append(("stop",))


def make(mode=True, hz=1000):
    calls = []
    gpio = types.SimpleNamespace(
        LOW=0, HIGH=1,
        PWM=lambda pin, frequency: Pwm(calls, pin, frequency),
        output=lambda pin, value: calls.append(("output", pin, value)))
    holder = methods_of(FILE, ["_validate_pwm_hz", "_stop_backlight_pwm", "set_backlight", "set_backlight_mode"], {"GPIO": gpio})
    holder.LED_PIN, holder.backlight_pwm, holder.backlight_mode, holder.backlight_pwm_hz = LED_PIN, None, mode, hz
    holder._validate_pwm_hz = staticmethod(holder._validate_pwm_hz)
    return holder(), calls


class BacklightTests(unittest.TestCase):

    def test_a_level_in_between_starts_a_pwm_at_the_configured_frequency(self):
        device, calls = make(hz=400)
        device.set_backlight(5)
        self.assertEqual(calls, [("PWM", LED_PIN, 400), ("start", 95)])

    def test_the_next_level_changes_the_duty_of_the_same_pwm(self):
        device, calls = make()
        device.set_backlight(5)
        calls.clear()
        device.set_backlight(50)
        self.assertEqual(calls, [("duty", 50)])

    def test_full_brightness_stops_the_pwm_and_holds_the_pin_on(self):
        device, calls = make()
        device.set_backlight(5)
        calls.clear()
        device.set_backlight(100)
        self.assertEqual(calls, [("stop",), ("output", LED_PIN, 0)])
        self.assertIsNone(device.backlight_pwm)

    def test_zero_stops_the_pwm_and_holds_the_pin_off(self):
        device, calls = make()
        device.set_backlight(5)
        calls.clear()
        device.set_backlight(0)
        self.assertEqual(calls, [("stop",), ("output", LED_PIN, 1)])

    def test_full_brightness_without_a_pwm_only_sets_the_pin(self):
        device, calls = make()
        device.set_backlight(100)
        self.assertEqual(calls, [("output", LED_PIN, 0)])

    def test_dimming_after_full_brightness_makes_a_new_pwm(self):
        device, calls = make(hz=300)
        device.set_backlight(100)
        calls.clear()
        device.set_backlight(5)
        self.assertEqual(calls, [("PWM", LED_PIN, 300), ("start", 95)])

    def test_a_level_out_of_range_is_ignored(self):
        device, calls = make()
        device.set_backlight(150)
        device.set_backlight(-1)
        self.assertEqual(calls, [])

    def test_the_simple_switch_mode_is_untouched(self):
        device, calls = make(mode=False)
        device.set_backlight(5)
        device.set_backlight(0)
        self.assertEqual(calls, [("output", LED_PIN, 0), ("output", LED_PIN, 1)])

    def test_the_frequency_must_be_a_number_above_zero(self):
        validate = make()[0]._validate_pwm_hz
        self.assertEqual(validate(400), 400.0)
        self.assertEqual(validate("200"), 200.0)
        for bad in (0, -5, "fast", None):
            with self.assertRaises(ValueError):
                validate(bad)


if __name__ == "__main__":
    unittest.main()
