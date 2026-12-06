"""`ups.battery_data: false`: a device without battery data says "unknown" at once, without mocking nor reading the I2C bus."""
import math
import os
import sys
import time
import types
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from support import *  # noqa: F401,F403

SOURCE = "pitxu/lib/utils/device_monitor.py"
NAMES = ["get_battery_voltage_and_capacity", "get_battery_level", "_sample_levels"]


class Log:
    def __init__(self): self.warnings = []
    def warning(self, m): self.warnings.append(m)


def make(battery_data=True, mocked=False, reading=(3.9, 77.0)):
    reads = []

    def read(address=None):
        reads.append(address)
        return reading

    reader = types.SimpleNamespace(battery_voltage_and_capacity=read)
    holder = methods_of(SOURCE, NAMES, {"PowerReader": reader, "time": time, "math": math, "SHARED_BATTERY_LEVEL": 7})()
    holder._battery_data, holder._ups_is_mocked, holder._ups_i2c_address = battery_data, mocked, 0x36
    holder.MOCKED_BATTERY_VOLTAGE, holder.MOCKED_BATTERY_LEVEL = 4.0, 50
    holder.BATTERY_READ_ATTEMPTS, holder.BATTERY_READ_RETRY_PAUSE_SECONDS = 3, 0
    holder.LEVELS_EVERY_SECONDS, holder.LEVELS_RETRY_AFTER_FAILURE_SECONDS = 60, 10
    holder._lock = __import__("threading").RLock()
    holder._xlog, holder._log_debug = Log(), lambda m: None
    holder._published, holder._published_battery_once, holder._last_levels_sampled_at = [], False, None
    holder._publish = lambda slot, value: holder._published.append(value)
    holder.get_mic_volume = holder.get_speaker_volume = holder.get_speaker_muted = lambda: None
    holder.reads = reads
    return holder


class BatteryDataTests(unittest.TestCase):

    def test_without_battery_data_it_is_unknown_and_nothing_is_read(self):
        holder = make(battery_data=False)
        self.assertIsNone(holder.get_battery_voltage_and_capacity())
        self.assertIsNone(holder.get_battery_level())
        self.assertEqual(holder.reads, [])
        self.assertEqual(holder._xlog.warnings, [])      # no "retry" warnings for a device that has nothing to read

    def test_it_is_not_mocked_either(self):
        holder = make(battery_data=False, mocked=True)
        self.assertIsNone(holder.get_battery_level())

    def test_the_battery_is_published_as_unknown(self):
        holder = make(battery_data=False)
        holder.get_battery_level()
        self.assertEqual(holder._published, [None])

    def test_the_levels_are_not_asked_again_soon_when_there_is_nothing_to_read(self):
        holder = make(battery_data=False)
        holder._last_levels_sampled_at = 1000.0
        holder._sample_levels()
        self.assertEqual(holder._last_levels_sampled_at, 1000.0)

    def test_a_failing_gauge_is_still_asked_again_soon(self):
        holder = make(battery_data=True, reading=None)
        holder._last_levels_sampled_at = 1000.0
        holder._sample_levels()
        self.assertNotEqual(holder._last_levels_sampled_at, 1000.0)
        self.assertEqual(len(holder.reads), 3)

    def test_by_default_everything_works_as_before(self):
        self.assertEqual(make().get_battery_level(), 77)
        self.assertEqual(make(mocked=True).get_battery_level(), 50)


class DistTests(unittest.TestCase):

    def test_the_dist_documents_the_switch_and_keeps_it_on(self):
        import yaml
        self.assertIs(yaml.safe_load(read_file(os.path.join(REPO, "config/main.yaml.dist")))["ups"]["battery_data"], True)


if __name__ == "__main__":
    unittest.main()
