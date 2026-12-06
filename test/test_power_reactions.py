"""The machine is shut down, rebooted or restarted only when the tool answered True (not on an error text from a device)."""
import os
import sys
import types
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from support import *  # noqa: F401,F403

SOURCE = "pitxu/lib/interaction/reactions.py"


class Pair:
    def __init__(self, name, result):
        self.function_name = name
        self.function_response = types.SimpleNamespace(response={"result": result})

    def has_response(self): return True


class Log:
    def __init__(self): self.lines = []
    def debug(self, m): self.lines.append(m)
    info = warning = error = debug


def make():
    holder = methods_of(SOURCE, ["react_on_function_call", "_power_request_confirmed"], {
        "FunctionCallPair": Pair, "SystemConversationFlow": types.SimpleNamespace(END_OF_CONVERSATION_TOOL_NAME="end"),
        "full_stack": lambda: ""})()
    holder.POWER_TOOLS = ("shutdown_local_machine", "reboot_local_machine", "restart_system")
    holder._xlog, holder.client_callbacks, holder.done = Log(), {}, []
    holder.handle_shutdown_request = lambda: holder.done.append("shutdown")
    holder.handle_reboot_request = lambda: holder.done.append("reboot")
    holder.handle_restart_request = lambda: holder.done.append("restart")
    return holder


class PowerTests(unittest.TestCase):

    def test_a_tool_that_answered_true_acts(self):
        holder = make()
        for name in ("shutdown_local_machine", "reboot_local_machine", "restart_system"):
            self.assertTrue(holder.react_on_function_call(Pair(name, True)))
        self.assertEqual(holder.done, ["shutdown", "reboot", "restart"])

    def test_anything_else_does_not_touch_the_machine(self):
        holder = make()
        for result in ("Error: this action is not available from this device.", "Error: the device did not answer.", False, None, 1, "True"):
            for name in ("shutdown_local_machine", "reboot_local_machine", "restart_system"):
                self.assertFalse(holder.react_on_function_call(Pair(name, result)), f"{name} {result!r}")
        self.assertEqual(holder.done, [])

    def test_a_response_without_the_expected_shape_does_not_act(self):
        holder = make()
        pair = Pair("shutdown_local_machine", True)
        pair.function_response = None
        self.assertFalse(holder.react_on_function_call(pair))
        self.assertEqual(holder.done, [])


if __name__ == "__main__":
    unittest.main()
