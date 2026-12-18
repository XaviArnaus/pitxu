"""
Closing the buttons releases their pins and stops what reads them, and the Client does not load the Google library.
"""
import ast
import os
import sys
import threading
import types
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from support import *  # noqa: F401,F403

BUTTONS = "pitxu/lib/gpio/buttons.py"


class Log:
    def __init__(self): self.lines = []
    def warning(self, message): self.lines.append(message)
    info = debug = error = warning


def holder(buttons: dict, mocked=None):
    cls = methods_of(BUTTONS, ["close"], {"threading": threading})
    h = cls()
    h.buttons, h.button_pins_per_name = buttons, {name: 1 for name in buttons}
    h._callbacks = {name: {} for name in buttons}
    h._pollers, h._poll_stop = {}, threading.Event()
    h.mocked_buttons_manager = mocked
    h._xlog = Log()
    return h


class ButtonsCloseTests(unittest.TestCase):

    def test_the_pins_of_real_buttons_are_released_and_the_poll_stops(self):
        closed = []
        h = holder({"a": types.SimpleNamespace(close=lambda: closed.append("a")),
                    "b": types.SimpleNamespace(close=lambda: closed.append("b"))})
        stopped = threading.Event()
        thread = threading.Thread(target=lambda: (h._poll_stop.wait(), stopped.set()))
        thread.start()
        h._pollers["a"] = thread
        h.close()
        self.assertEqual(sorted(closed), ["a", "b"])
        self.assertTrue(stopped.is_set())
        self.assertEqual((h.buttons, h._pollers), ({}, {}))

    def test_a_pin_that_fails_to_release_does_not_stop_the_next_ones(self):
        closed = []

        def broken(): raise RuntimeError("busy")
        h = holder({"a": types.SimpleNamespace(close=broken), "b": types.SimpleNamespace(close=lambda: closed.append("b"))})
        h.close()
        self.assertEqual(closed, ["b"])
        self.assertTrue(any("[a]" in line for line in h._xlog.lines))

    def test_the_mocked_ones_have_nothing_to_release_but_their_listener_stops(self):
        stops = []
        h = holder({"a": types.SimpleNamespace()}, mocked=types.SimpleNamespace(stop_listening=lambda: stops.append(1)))
        h.close()
        self.assertEqual(stops, [1])

    def test_it_can_be_closed_twice(self):
        h = holder({"a": types.SimpleNamespace(close=lambda: None)})
        h.close()
        h.close()


class GoogleLibraryTests(unittest.TestCase):

    def test_the_objects_the_client_loads_only_use_the_google_library_for_type_hints(self):
        for path in ("pitxu/lib/objects/chatbot_response.py", "pitxu/lib/objects/function_call.py"):
            tree = ast.parse(read_file(os.path.join(REPO, path)))
            for node in tree.body:
                if isinstance(node, (ast.Import, ast.ImportFrom)):
                    name = node.module if isinstance(node, ast.ImportFrom) else node.names[0].name
                    self.assertFalse((name or "").startswith("google"), f"{path} loads {name} when imported")
            self.assertIn("from __future__ import annotations", read_file(os.path.join(REPO, path)))


if __name__ == "__main__":
    unittest.main()
