"""The network IP tool on a device: the address, or unknown when there is none."""
import logging
import os
import sys
import types
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from support import *  # noqa: F401,F403

SOURCE = "pitxu/lib/command/system/network.py"


class Log:
    def __init__(self): self.lines = []
    def info(self, m): self.lines.append(m)
    debug = warning = error = info


def make(default_interface):
    reader = types.SimpleNamespace(default_interface=default_interface)
    holder = methods_of(SOURCE, ["get_local_network_ip", "callback_get_local_network_ip"],
                        {"logging": logging, "Interaction": object, "NetworkReader": reader,
                         "full_stack": lambda: ""})()
    holder._xlog = Log()
    shown = []
    holder.interaction = types.SimpleNamespace(
        show_arbitrary_text_on_foreground_while_speaking=lambda icon, text, font_size: shown.append((icon, text)),
        get_canvas_from_foreground_display=lambda: types.SimpleNamespace(FONT_SIZE_HUGE=60))
    holder.log, holder.shown = Log(), shown
    return holder


class NetworkIpTests(unittest.TestCase):

    def test_returns_the_ip(self):
        self.assertEqual(make(lambda: {"ip": "192.168.1.5"}).get_local_network_ip(), "192.168.1.5")

    def test_no_interface_or_ip_is_an_error_text(self):
        self.assertTrue(make(lambda: None).get_local_network_ip().startswith("Error"))
        self.assertTrue(make(lambda: {"ip": None}).get_local_network_ip().startswith("Error"))

    def test_an_exception_is_an_error_text(self):
        def boom(): raise OSError("down")
        self.assertTrue(make(boom).get_local_network_ip().startswith("Error"))

    def test_the_screen_shows_the_ip(self):
        holder = make(lambda: None)
        holder.callback_get_local_network_ip(holder.log, holder.interaction, "10.0.0.2")
        self.assertEqual(holder.shown, [("🌐", "10.0.0.2")])

    def test_the_screen_shows_unknown_and_not_the_error(self):
        for value in ("Error getting the IP address: x", None, ""):
            holder = make(lambda: None)
            holder.callback_get_local_network_ip(holder.log, holder.interaction, value)
            self.assertEqual(holder.shown, [("❓", "Unknown")], repr(value))


if __name__ == "__main__":
    unittest.main()
