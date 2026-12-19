"""What a tool accepted during an answer is done whatever the last call of the answer was (restart, reboot, shutdown, language)."""
import os
import sys
import time
import types
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from support import *  # noqa: F401,F403

from pitxu.lib.tooling.tool_roles import plan_tool_calls

from pitxu.lib.objects.chatbot_response import ChatbotResponse
from pitxu.lib.tooling.pending_requests import PendingRequests
from pitxu.lib.utils.text import Text

REACTIONS = "pitxu/lib/interaction/reactions.py"
POWER = "pitxu/lib/command/system/power_management.py"


class Log:
    def debug(self, m): pass
    info = warning = error = debug


class RegistryTests(unittest.TestCase):

    def setUp(self): PendingRequests.clear()
    def tearDown(self): PendingRequests.clear()

    def test_a_request_is_taken_once(self):
        PendingRequests.set("restart_application")
        self.assertTrue(PendingRequests.take("restart_application"))
        self.assertIsNone(PendingRequests.take("restart_application"))

    def test_the_most_drastic_power_request_wins_and_the_others_are_forgotten(self):
        PendingRequests.set("restart_application")
        PendingRequests.set("shutdown_local_machine")
        self.assertEqual(PendingRequests.take_first(PendingRequests.POWER), "shutdown_local_machine")
        self.assertIsNone(PendingRequests.take_first(PendingRequests.POWER))

    def test_nothing_pending_is_none(self):
        self.assertIsNone(PendingRequests.take_first(PendingRequests.POWER))

    def test_an_old_request_is_not_of_this_answer(self):
        PendingRequests._requests["restart_application"] = (True, time.monotonic() - PendingRequests.MAX_AGE_SECONDS - 1)
        self.assertIsNone(PendingRequests.take_first(PendingRequests.POWER))

    def test_clear_forgets_everything(self):
        PendingRequests.set("restart_application"); PendingRequests.set("language", "ca")
        PendingRequests.clear()
        self.assertIsNone(PendingRequests.take("restart_application"))
        self.assertIsNone(PendingRequests.take("language"))


class PowerToolsTests(unittest.TestCase):
    """ The tools leave the request when they run. """

    def setUp(self): PendingRequests.clear()
    def tearDown(self): PendingRequests.clear()

    def test_each_power_tool_leaves_its_request(self):
        for tool, kind in (("restart_application", "restart_application"), ("reboot_local_machine", "reboot_local_machine"),
                           ("shutdown_local_machine", "shutdown_local_machine")):
            holder = methods_of(POWER, [tool], {"PendingRequests": PendingRequests})()
            self.assertIs(getattr(holder, tool)(), True)
            self.assertEqual(PendingRequests.take_first(PendingRequests.POWER), kind)


class ReactionTests(unittest.TestCase):

    def setUp(self): PendingRequests.clear()
    def tearDown(self): PendingRequests.clear()

    def react(self, pending=(), closes=True, fails=False):
        for kind in pending:
            PendingRequests.set(kind)
        holder = methods_of(REACTIONS, ["react_on_answer", "_react_on_power_request", "_show_answer_tables"], {
            "plan_tool_calls": plan_tool_calls, "ChatbotResponse": ChatbotResponse, "PendingRequests": PendingRequests, "LanguageChangeRequest": types.SimpleNamespace(take=lambda: None),
            "Text": Text, "full_stack": lambda: ""})()
        holder.done, holder.reacted = [], []
        holder._xlog = Log()
        holder._xconfig = types.SimpleNamespace(get=lambda key, default=None: default)
        holder._xparams = types.SimpleNamespace(get=lambda key, default=None: default)
        holder._closed_by_a_reaction = False
        holder.interaction = types.SimpleNamespace(
            reset_animation_requested=lambda: None, get_animation_requested=lambda: None,
            show_arbitrary_text_on_foreground_while_speaking=lambda **kwargs: holder.reacted.append("text"))

        def handler(name):
            def run():
                holder.done.append(name)
                if fails:
                    raise RuntimeError("boom")
                holder._closed_by_a_reaction = closes
            return run
        holder.handle_shutdown_request = handler("shutdown")
        holder.handle_reboot_request = handler("reboot")
        holder.handle_restart_request = handler("restart")
        holder.show_emotion = lambda label: holder.reacted.append("emotion")
        # The last call of the answer is a memory entry: the history does not have the power tool.
        response = ChatbotResponse.from_dict({"text": "Done.", "emotion": "smile", "function_call_history": []})
        holder.returned = holder.react_on_answer(response)
        return holder

    def test_the_restart_is_done_although_the_last_call_was_another_tool(self):
        holder = self.react(["restart_application"])
        self.assertEqual(holder.done, ["restart"])
        self.assertEqual(holder.reacted, [])

    def test_reboot_and_shutdown_too(self):
        self.assertEqual(self.react(["reboot_local_machine"]).done, ["reboot"])
        self.assertEqual(self.react(["shutdown_local_machine"]).done, ["shutdown"])

    def test_with_several_requests_only_the_most_drastic_is_done(self):
        self.assertEqual(self.react(["restart_application", "reboot_local_machine"]).done, ["reboot"])

    def test_without_a_request_the_answer_is_reacted_to_as_usual(self):
        holder = self.react()
        self.assertEqual(holder.done, [])
        self.assertEqual(holder.reacted, ["text", "emotion"])

    def test_a_request_that_could_not_be_done_goes_on_as_usual(self):
        holder = self.react(["restart_application"], fails=True)
        self.assertEqual(holder.done, ["restart"])
        self.assertEqual(holder.reacted, ["text", "emotion"])


if __name__ == "__main__":
    unittest.main()
