"""The shared memory monitor: a callback registered while its flag is already at the value must run, even if a pass was running (no hardware)."""
import os
import sys
import threading
import types
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from support import *  # noqa: F401,F403

FILE = "pitxu/lib/core/shared_memory_monitor.py"
NAMES = ["set_callback_for_shared_memory_flag", "remove_callback_for_shared_memory_flag", "did_shared_memory_flag_change_to_activation_value",
         "did_previous_callback_to_dependant_ran_already", "trigger_callback_for_shared_memory_flag", "get_shared_memory_flag_name_for",
         "_check_shared_memory_flags"]

FLAG = 3


class Memory:
    """ The flags, and a hook that runs when a flag is read (to register something in the middle of a pass). """
    def __init__(self):
        self.flags = {FLAG: False}
        self._map_index_to_flag = {FLAG: "network_busy"}
        self.on_read = None

    def read_shared_memory_flag(self, flag):
        value = self.flags[flag]
        if self.on_read is not None:
            hook, self.on_read = self.on_read, None
            hook()
        return value


def make():
    monitor = methods_of(FILE, NAMES, {})()
    monitor.shared_memory = Memory()
    monitor._shared_memory_flag_to_callback = []
    monitor._shared_memory_flag_previous_value = {}
    monitor._forced_checks = set()
    monitor._forced_checks_lock = threading.Lock()
    monitor._log_debug = lambda message: None
    monitor._xlog = types.SimpleNamespace(warning=lambda m: None, info=lambda m: None, debug=lambda m: None)
    monitor.after = 0
    monitor._after_callbacks_triggered = lambda: setattr(monitor, "after", monitor.after + 1)
    return monitor


def register_pair(monitor, calls, name="x"):
    """ What the Painter registers for a paint: one callback that sets it, and a dependant one that removes it. """
    def set_it():
        calls.append("set")
        monitor.remove_callback_for_shared_memory_flag(f"SET_{name}", FLAG, True)

    def remove_it():
        calls.append("remove")
        monitor.remove_callback_for_shared_memory_flag(f"REMOVE_{name}", FLAG, False)

    monitor.set_callback_for_shared_memory_flag(f"SET_{name}", FLAG, True, set_it, False)
    monitor.set_callback_for_shared_memory_flag(f"REMOVE_{name}", FLAG, False, remove_it, True)


class AlreadyAtTheValueTests(unittest.TestCase):

    def test_registered_while_the_flag_is_down_it_runs_when_it_goes_up_and_the_removal_when_it_goes_down(self):
        monitor, calls = make(), []
        register_pair(monitor, calls)
        monitor._check_shared_memory_flags()
        self.assertEqual(calls, [])
        monitor.shared_memory.flags[FLAG] = True
        monitor._check_shared_memory_flags()
        self.assertEqual(calls, ["set"])
        monitor.shared_memory.flags[FLAG] = False
        monitor._check_shared_memory_flags()
        self.assertEqual(calls, ["set", "remove"])

    def test_registered_while_the_flag_is_already_up_it_runs_at_once(self):
        monitor, calls = make(), []
        monitor.shared_memory.flags[FLAG] = True
        register_pair(monitor, calls)
        monitor._check_shared_memory_flags()
        self.assertEqual(calls, ["set"])
        monitor.shared_memory.flags[FLAG] = False
        monitor._check_shared_memory_flags()
        self.assertEqual(calls, ["set", "remove"])

    def test_registered_again_while_the_flag_stays_up_it_runs_again(self):
        # The same flag, a second paint: the flag did not change, and the second paint is still due.
        monitor, calls = make(), []
        monitor.shared_memory.flags[FLAG] = True
        register_pair(monitor, calls, "first")
        monitor._check_shared_memory_flags()
        register_pair(monitor, calls, "second")
        monitor._check_shared_memory_flags()
        self.assertEqual(calls, ["set", "set"])
        monitor.shared_memory.flags[FLAG] = False
        monitor._check_shared_memory_flags()
        self.assertEqual(sorted(calls), ["remove", "remove", "set", "set"])

    def test_registered_in_the_middle_of_a_pass_that_saw_the_flag_up_it_is_not_lost(self):
        # The case that left the scanner (or the mouth) without its SET: the pass had read the flag when the callback arrived,
        #   and wrote it as "previous" afterwards. The next pass found no change, and the callback waited for ever.
        monitor, calls = make(), []
        monitor.shared_memory.flags[FLAG] = True
        register_pair(monitor, [], "old")
        monitor._check_shared_memory_flags()            # the flag is up and known by the monitor
        monitor.shared_memory.on_read = lambda: register_pair(monitor, calls, "late")
        monitor._check_shared_memory_flags()            # the registration lands in the middle of this pass
        monitor._check_shared_memory_flags()            # the next one has to run it
        self.assertEqual(calls, ["set"])
        monitor.shared_memory.flags[FLAG] = False
        monitor._check_shared_memory_flags()
        self.assertEqual(calls, ["set", "remove"])

    def test_the_mark_is_used_once_so_a_callback_does_not_run_again_without_a_change(self):
        monitor, calls = make(), []
        monitor.shared_memory.flags[FLAG] = True
        runs = []
        monitor.set_callback_for_shared_memory_flag("always", FLAG, True, lambda: runs.append(1), False)
        for _ in range(4):
            monitor._check_shared_memory_flags()
        self.assertEqual(len(runs), 1)

    def test_the_removal_does_not_run_for_a_flag_that_never_went_up(self):
        monitor, calls = make(), []
        register_pair(monitor, calls)
        for _ in range(3):
            monitor._check_shared_memory_flags()
        self.assertEqual(calls, [])


if __name__ == "__main__":
    unittest.main()
