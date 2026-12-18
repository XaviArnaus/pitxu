"""What the screen shows for the power tools when a device cannot read a value (the Zero: no battery data, no fan)."""
import logging
import os
import sys
import types
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from support import *  # noqa: F401,F403

SOURCE = "pitxu/lib/command/system/power_management.py"
NAMES = ["_is_unknown", "_show_unknown", "callback_battery_level", "callback_get_power_consumption",
         "callback_get_total_charging_estimation_time", "callback_system_temperature_and_fan_speed"]


class Log:
    def __init__(self): self.lines = []
    def info(self, m): self.lines.append(m)
    debug = warning = error = info


def make():
    holder = methods_of(SOURCE, NAMES, {"logging": logging, "Interaction": object})()
    holder.UNKNOWN = -1
    shown = []
    holder.interaction = types.SimpleNamespace(
        show_arbitrary_text_on_foreground_while_speaking=lambda icon, text, font_size: shown.append((icon, text)),
        get_canvas_from_foreground_display=lambda: types.SimpleNamespace(FONT_SIZE_HUGE=60, FONT_SIZE_BIG=40))
    holder.log, holder.shown = Log(), shown
    return holder


class UnknownTests(unittest.TestCase):

    def test_what_counts_as_unknown(self):
        holder = make()
        for value in (None, "unknown", -1, -1.0, "-1"):
            self.assertTrue(holder._is_unknown(value), repr(value))
        for value in (0, 0.0, 80, 12.5, "2h 3m", True, {"a": 1}):
            self.assertFalse(holder._is_unknown(value), repr(value))

    def test_a_battery_that_cannot_be_read_is_shown_as_unknown_and_not_as_minus_one(self):
        holder = make()
        for value in (-1, "unknown", None):
            holder.shown.clear()
            holder.callback_battery_level(holder.log, holder.interaction, value)
            self.assertEqual(holder.shown, [("❓", "Unknown")], repr(value))

    def test_a_known_battery_is_shown_as_before(self):
        holder = make()
        holder.callback_battery_level(holder.log, holder.interaction, 80)
        holder.callback_battery_level(holder.log, holder.interaction, 12)
        holder.callback_battery_level(holder.log, holder.interaction, 0)
        self.assertEqual(holder.shown, [("🔋", "80 %"), ("🪫", "12 %"), ("🪫", "0 %")])

    def test_the_power_consumption(self):
        holder = make()
        holder.callback_get_power_consumption(holder.log, holder.interaction, -1.0)
        holder.callback_get_power_consumption(holder.log, holder.interaction, 3.5)
        self.assertEqual(holder.shown, [("❓", "Unknown"), ("⚡️", "3.5 W")])

    def test_the_time_to_full_charge(self):
        holder = make()
        holder.callback_get_total_charging_estimation_time(holder.log, holder.interaction, -1)
        holder.callback_get_total_charging_estimation_time(holder.log, holder.interaction, "1h 20m")
        self.assertEqual(holder.shown, [("❓", "Unknown"), ("⏳", "1h 20m to full charge")])


class TemperatureTests(unittest.TestCase):

    def show(self, **value):
        holder = make()
        holder.callback_system_temperature_and_fan_speed(holder.log, holder.interaction, value)
        return holder.shown[0]

    def test_a_device_without_fan_shows_its_temperature(self):
        icon, text = self.show(cpu_temperature=48.2, cpu_fan_speed=-1, case_fans={})
        self.assertEqual(icon, "🌡️")
        self.assertIn("48.2 °C", text)
        self.assertNotIn("RPM", text)
        self.assertNotIn("Error", text)

    def test_with_a_fan_both_are_shown(self):
        _, text = self.show(cpu_temperature=55, cpu_fan_speed=3000, case_fans={"front": 0.5})
        self.assertIn("55 °C", text)
        self.assertIn("3000 RPM", text)
        self.assertIn("front: 50%", text)

    def test_without_a_temperature_it_is_an_error(self):
        _, text = self.show(cpu_temperature=-1, cpu_fan_speed=3000, case_fans={})
        self.assertIn("Error reading values", text)


if __name__ == "__main__":
    unittest.main()
