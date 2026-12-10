"""
Status lines that do not wake up a blank screen (the idle mode): the flag from the Status shortcut to the paint (no hardware).
"""
import os
import sys
import types
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from support import *  # noqa: F401,F403

STATUS = "pitxu/lib/interaction/shortcuts/status.py"
DSI = "pitxu/lib/abstract/base_lcd.py"      # what the LCD displays share (DsiLcd and SpiLcd inherit it)
VISUALIZER = "pitxu/lib/canvas_v2/visualizer.py"
INTERACTION = "pitxu/lib/interaction/interaction.py"


def status():
    sent = []
    holder = methods_of(STATUS, ["add_new_status_line", "set_lines_wake_screen"], {
        "XprocAction": types.SimpleNamespace(STATUS_LINE="status_line")})()
    holder.status_lines, holder.how_many_status_lines_to_keep, holder.startup_screen_pending = [], 12, True
    holder.lines_wake_screen = True
    holder._xlog = types.SimpleNamespace(warning=lambda m: None)
    holder.get_queue = lambda: "queue"
    holder.process_pool = types.SimpleNamespace(send=lambda queue, action, payload: sent.append(payload))
    return holder, sent


class StatusTests(unittest.TestCase):

    def test_a_line_wakes_the_screen_by_default(self):
        holder, sent = status()
        holder.add_new_status_line("🔧 Time", None)
        self.assertTrue(sent[0]["wake_screen"])

    def test_a_line_can_say_that_it_does_not(self):
        holder, sent = status()
        holder.add_new_status_line("📡 Remote", "blue", wake_screen=False)
        self.assertFalse(sent[0]["wake_screen"])
        self.assertEqual(sent[0]["entries"], [("📡 Remote", "blue")])

    def test_the_default_can_be_changed_and_restored_for_the_lines_that_do_not_say_it(self):
        holder, sent = status()
        holder.set_lines_wake_screen(False)
        holder.add_new_status_line("🔧 Time")
        holder.add_new_status_line("🔧 Forced", wake_screen=True)
        holder.set_lines_wake_screen(True)
        holder.add_new_status_line("🔧 Back")
        self.assertEqual([payload["wake_screen"] for payload in sent], [False, True, True])

    def test_the_history_keeps_every_line_whatever_the_flag(self):
        holder, sent = status()
        holder.set_lines_wake_screen(False)
        holder.add_new_status_line("a")
        holder.add_new_status_line("b")
        self.assertEqual([text for text, _ in sent[-1]["entries"]], ["a", "b"])


class WiringTests(unittest.TestCase):

    def test_the_flag_reaches_the_paint(self):
        self.assertIn('"wake_screen": param.get("wake_screen", True)', read_file(os.path.join(REPO, DSI)))
        self.assertIn('bool(param.get("wake_screen", True))', read_file(os.path.join(REPO, VISUALIZER)))

    def test_the_interaction_hands_it_over(self):
        source = read_file(os.path.join(REPO, INTERACTION))
        self.assertIn("self.status.add_new_status_line(text, color, wake_screen)", source)
        self.assertIn("self.status.set_lines_wake_screen(wake_screen)", source)


if __name__ == "__main__":
    unittest.main()
