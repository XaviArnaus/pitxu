"""
The idle mode changes tell who asked for them: the answer to "what woke the screen up".
"""
import os
import sys
import types
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from support import *  # noqa: F401,F403

INTERACTION = "pitxu/lib/interaction/interaction.py"


def interaction(idle: bool):
    lines, flag = [], [idle]
    names = ["set_idle_mode_on", "set_idle_mode_off", "is_idle_mode_on", "_caller_chain"]
    holder = methods_of(INTERACTION, names, {"SHARED_DSI_LCD_IDLE_MODE": 10})()
    holder._xlog = types.SimpleNamespace(info=lines.append)
    memory = types.SimpleNamespace(
        read_shared_memory_flag=lambda f: flag[0],
        write_shared_memory_flag=lambda f, v: flag.__setitem__(0, v))
    holder.process_pool = types.SimpleNamespace(get_memory_manager=lambda: memory)
    return holder, lines, flag


def some_caller_that_wakes_up(holder):
    holder.set_idle_mode_off()


class IdleModeLogTests(unittest.TestCase):

    def test_waking_up_tells_who_did_it(self):
        holder, lines, flag = interaction(idle=True)
        some_caller_that_wakes_up(holder)
        self.assertFalse(flag[0])
        self.assertEqual(1, len(lines))
        self.assertIn("Idle mode OFF", lines[0])
        self.assertIn("some_caller_that_wakes_up", lines[0])      # the caller of set_idle_mode_off, not the log helper
        self.assertIn("test_idle_mode_log.py:", lines[0])

    def test_going_idle_tells_who_did_it(self):
        holder, lines, flag = interaction(idle=False)
        holder.set_idle_mode_on()
        self.assertTrue(flag[0])
        self.assertIn("Idle mode ON", lines[0])
        self.assertIn("test_going_idle_tells_who_did_it", lines[0])

    def test_it_logs_only_when_the_mode_really_changes(self):
        holder, lines, _ = interaction(idle=False)
        holder.set_idle_mode_off(); holder.set_idle_mode_off()
        holder.set_idle_mode_on(); holder.set_idle_mode_on()
        self.assertEqual(1, len(lines))


if __name__ == "__main__":
    unittest.main()
